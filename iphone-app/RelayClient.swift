import Foundation
import Combine
import AVFoundation
import AudioToolbox

/// Connects to the Mac relay over WebSocket on your home Wi-Fi:
///   - receives announcement AUDIO (the Mac's shared Kokoro voice) and plays it,
///   - streams your mic back as 16 kHz mono PCM for the Mac to transcribe + send.
final class RelayClient: NSObject, ObservableObject, AVAudioPlayerDelegate {
    @Published var status = "Not connected"
    @Published var lastText = ""
    @Published var connected = false

    private var ws: URLSessionWebSocketTask?
    private let engine = AVAudioEngine()
    private var player: AVAudioPlayer?
    private var converter: AVAudioConverter?
    private let target = AVAudioFormat(commonFormat: .pcmFormatInt16,
                                       sampleRate: 16000, channels: 1,
                                       interleaved: true)!
    private var speaking = false

    // MARK: connection

    func connect(host: String, token: String) {
        // Ask for the mic first; without permission the audio engine crashes.
        AVAudioApplication.requestRecordPermission { [weak self] granted in
            DispatchQueue.main.async {
                guard let self else { return }
                guard granted else { self.status = "Microphone denied"; return }
                self.configureAudioSession()
                // Connect to the CLOUD relay over the internet (wss). `host` is
                // your relay domain, e.g. voice-imessage-relay.fly.dev
                guard let url = URL(string:
                    "wss://\(host)/ws?token=\(token)&role=phone") else { return }
                let session = URLSession(configuration: .default)
                self.ws = session.webSocketTask(with: url)
                self.ws?.resume()
                self.status = "Connecting…"
                self.connected = true
                self.receiveLoop()
                self.startMic()
            }
        }
    }

    func disconnect() {
        ws?.cancel(with: .goingAway, reason: nil)
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        status = "Not connected"
        connected = false
    }

    private func configureAudioSession() {
        let s = AVAudioSession.sharedInstance()
        try? s.setCategory(.playAndRecord, mode: .voiceChat,
                           options: [.allowBluetooth, .defaultToSpeaker, .mixWithOthers])
        try? s.setActive(true)
    }

    // MARK: incoming control messages

    private func receiveLoop() {
        ws?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .failure:
                DispatchQueue.main.async {
                    self.status = "Disconnected"; self.connected = false
                }
            case .success(let msg):
                if case .string(let text) = msg { self.handle(text) }
                if case .data(let data) = msg {          // announcement audio (WAV)
                    DispatchQueue.main.async { self.playAudio(data) }
                }
                self.receiveLoop()
            }
        }
    }

    private func handle(_ text: String) {
        guard let data = text.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = obj["type"] as? String else { return }
        let body = obj["text"] as? String ?? ""
        DispatchQueue.main.async {
            switch type {
            case "say":                       // display only; the audio arrives
                self.status = "Connected"      // as a separate binary WAV frame
                self.lastText = body
            case "ready":                     // sender done typing → your turn
                AudioServicesPlaySystemSound(1113)
            case "sent":
                self.lastText = "✓ sent: \(body)"
            case "transcript":
                self.lastText = body
            default: break
            }
        }
    }

    // MARK: speaking (downlink) — play the Mac's synthesized announcement audio

    private func playAudio(_ data: Data) {
        speaking = true
        sendSpeaking(true)               // Mac ignores the mic while this plays
        do {
            let p = try AVAudioPlayer(data: data)
            p.delegate = self
            self.player = p
            p.play()
        } catch {
            speaking = false
            sendSpeaking(false)
        }
    }

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully: Bool) {
        speaking = false
        sendSpeaking(false)   // chime comes via the "ready" message, not here
    }

    private func sendSpeaking(_ v: Bool) {
        ws?.send(.string("{\"type\":\"speaking\",\"value\":\(v)}")) { _ in }
    }

    // MARK: mic streaming (uplink)

    private func startMic() {
        let input = engine.inputNode
        input.removeTap(onBus: 0)                 // defensive: never double-tap
        let hw = input.inputFormat(forBus: 0)
        guard hw.channelCount > 0 else {          // mic not ready -> don't crash
            status = "Mic unavailable"
            return
        }
        converter = AVAudioConverter(from: hw, to: target)
        input.installTap(onBus: 0, bufferSize: 1024, format: hw) { [weak self] buf, _ in
            self?.process(buf)
        }
        engine.prepare()
        try? engine.start()
    }

    private func process(_ buffer: AVAudioPCMBuffer) {
        guard !speaking, let converter else { return }
        let ratio = target.sampleRate / buffer.format.sampleRate
        let cap = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: cap) else { return }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true; status.pointee = .haveData; return buffer
        }
        guard out.frameLength > 0, let ch = out.int16ChannelData else { return }
        let data = Data(bytes: ch[0], count: Int(out.frameLength) * 2)
        ws?.send(.data(data)) { _ in }
    }
}
