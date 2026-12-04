// omp-system-audio-tap: Streams all macOS system output audio as 16 kHz mono
// signed 16-bit little-endian PCM to stdout using Core Audio Process Taps
// (macOS 14.2+). Designed as the far-end AEC reference for omp-voice-controller.
//
// Build:
//   swiftc -O -framework CoreAudio -framework AudioToolbox -framework Foundation \
//     tools/system_audio_tap.swift -o bin/omp-system-audio-tap

import AudioToolbox
import CoreAudio
import Foundation

private let targetRate: Double = 16000.0
private let outChunkSamples = 160  // 10 ms at 16 kHz (matches WebRTC AEC frame)

private final class TapState {
    var sourceRate: Double = 48000.0
    var phase: Double = 0.0
    var prevSample: Float = 0.0
    var outBuf: [Int16] = []
    var active = true

    init() {
        outBuf.reserveCapacity(outChunkSamples * 4)
    }

    func process(samples: UnsafePointer<Float>, frames: Int, channels: Int) {
        guard active, frames > 0, channels > 0 else { return }
        let step = sourceRate / targetRate
        var p = phase
        while p < Double(frames) {
            let idx = Int(p)
            let frac = Float(p - Double(idx))
            let s0: Float
            if idx == 0 {
                s0 = prevSample
            } else {
                var sum: Float = 0
                let base = (idx - 1) * channels
                for c in 0..<channels { sum += samples[base + c] }
                s0 = sum / Float(channels)
            }
            let s1: Float
            do {
                var sum: Float = 0
                let base = idx * channels
                for c in 0..<channels { sum += samples[base + c] }
                s1 = sum / Float(channels)
            }
            let interp = s0 + (s1 - s0) * frac
            let clamped = max(-1.0, min(1.0, interp))
            outBuf.append(Int16(clamped * 32767.0))
            p += step
        }
        // Save last mono sample for continuity into next callback
        var lastSum: Float = 0
        let lastBase = (frames - 1) * channels
        for c in 0..<channels { lastSum += samples[lastBase + c] }
        prevSample = lastSum / Float(channels)
        phase = p - Double(frames)

        if outBuf.count >= outChunkSamples {
            let byteCount = outBuf.count * MemoryLayout<Int16>.size
            let written = outBuf.withUnsafeBytes { raw -> Int in
                guard let base = raw.baseAddress else { return -1 }
                return Darwin.write(STDOUT_FILENO, base, byteCount)
            }
            outBuf.removeAll(keepingCapacity: true)
            if written <= 0 {
                active = false
            }
        }
    }
}

private func logErr(_ msg: String) {
    FileHandle.standardError.write(Data((msg + "\n").utf8))
}

private func getDeviceProperty<T>(
    _ objectID: AudioObjectID,
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal,
    element: AudioObjectPropertyElement = kAudioObjectPropertyElementMain,
    defaultValue: T
) -> (OSStatus, T) {
    var addr = AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: element)
    var val = defaultValue
    var size = UInt32(MemoryLayout<T>.size)
    let status = AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &val)
    return (status, val)
}

private func getStringProperty(
    _ objectID: AudioObjectID,
    selector: AudioObjectPropertySelector
) -> String? {
    var addr = AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var cfStr: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let status = AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &cfStr)
    guard status == noErr, let str = cfStr?.takeRetainedValue() else { return nil }
    return str as String
}

private var gRunning = true

private func main() {
    signal(SIGPIPE, SIG_IGN)
    signal(SIGINT) { _ in gRunning = false }
    signal(SIGTERM) { _ in gRunning = false }

    let tapDesc = CATapDescription(monoGlobalTapButExcludeProcesses: [])
    tapDesc.name = "omp-system-audio-tap"
    tapDesc.isPrivate = true
    tapDesc.muteBehavior = .unmuted

    var tapID = AudioObjectID(kAudioObjectUnknown)
    var status = AudioHardwareCreateProcessTap(tapDesc, &tapID)
    guard status == noErr else {
        logErr("AudioHardwareCreateProcessTap failed: \(status)")
        exit(2)
    }
    defer {
        AudioHardwareDestroyProcessTap(tapID)
    }

    guard let tapUID = getStringProperty(tapID, selector: kAudioTapPropertyUID) else {
        logErr("Failed to read tap UID")
        exit(3)
    }

    let aggUID = "com.akshay.omp-system-audio-tap.\(getpid())"
    let aggDesc: [String: Any] = [
        kAudioAggregateDeviceNameKey as String: "OMP System Audio Tap",
        kAudioAggregateDeviceUIDKey as String: aggUID,
        kAudioAggregateDeviceIsPrivateKey as String: true,
        kAudioAggregateDeviceIsStackedKey as String: false,
        kAudioAggregateDeviceTapAutoStartKey as String: true,
        kAudioAggregateDeviceTapListKey as String: [
            [
                kAudioSubTapUIDKey as String: tapUID,
                kAudioSubTapDriftCompensationKey as String: true,
            ]
        ],
    ]

    var aggID = AudioObjectID(kAudioObjectUnknown)
    status = AudioHardwareCreateAggregateDevice(aggDesc as CFDictionary, &aggID)
    guard status == noErr else {
        logErr("AudioHardwareCreateAggregateDevice failed: \(status)")
        exit(4)
    }
    defer {
        AudioHardwareDestroyAggregateDevice(aggID)
    }

    var asbd = AudioStreamBasicDescription()
    let (fmtStatus, fmt) = getDeviceProperty(
        tapID,
        selector: kAudioTapPropertyFormat,
        defaultValue: asbd
    )
    if fmtStatus == noErr {
        asbd = fmt
    } else {
        asbd.mSampleRate = 48000.0
        asbd.mChannelsPerFrame = 1
    }

    let state = TapState()
    state.sourceRate = asbd.mSampleRate > 0 ? asbd.mSampleRate : 48000.0
    logErr("tap ready rate=\(Int(state.sourceRate)) ch=\(asbd.mChannelsPerFrame) uid=\(tapUID)")

    var procID: AudioDeviceIOProcID?
    let ioBlock: AudioDeviceIOBlock = { _, inInputData, _, _, _ in
        let bufList = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inInputData))
        guard let first = bufList.first, let mData = first.mData else { return }
        let channels = max(1, Int(first.mNumberChannels))
        let floatCount = Int(first.mDataByteSize) / MemoryLayout<Float>.size
        let frames = floatCount / channels
        let ptr = mData.assumingMemoryBound(to: Float.self)
        state.process(samples: ptr, frames: frames, channels: channels)
    }

    status = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, nil, ioBlock)
    guard status == noErr, let ioProc = procID else {
        logErr("AudioDeviceCreateIOProcIDWithBlock failed: \(status)")
        exit(5)
    }
    defer {
        AudioDeviceStop(aggID, ioProc)
        AudioDeviceDestroyIOProcID(aggID, ioProc)
    }

    status = AudioDeviceStart(aggID, ioProc)
    guard status == noErr else {
        logErr("AudioDeviceStart failed: \(status)")
        exit(6)
    }

    while gRunning && state.active {
        usleep(50_000)
    }
}

main()
