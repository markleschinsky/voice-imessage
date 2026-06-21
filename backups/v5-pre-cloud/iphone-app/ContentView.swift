import SwiftUI

struct ContentView: View {
    @StateObject private var relay = RelayClient()

    // Pre-filled with your Mac's current Wi-Fi IP and relay token.
    // If your Mac's IP changes, update it here (or we'll add discovery later).
    @AppStorage("host") private var host = "10.27.16.133"
    @AppStorage("token") private var token = "YOUR_RELAY_TOKEN_HERE"

    var body: some View {
        VStack(spacing: 28) {
            Spacer()

            Text(relay.lastText.isEmpty ? "—" : relay.lastText)
                .font(.title3)
                .multilineTextAlignment(.center)
                .padding(.horizontal)

            Text(relay.status)
                .font(.subheadline)
                .foregroundStyle(.secondary)

            Button(relay.connected ? "Disconnect" : "Connect") {
                if relay.connected { relay.disconnect() }
                else { relay.connect(host: host, token: token) }
            }
            .font(.title2.bold())
            .padding(.horizontal, 40).padding(.vertical, 16)
            .background(relay.connected ? Color.gray : Color.green)
            .foregroundColor(.white)
            .clipShape(Capsule())

            Spacer()

            VStack(spacing: 8) {
                TextField("Mac IP", text: $host)
                    .textFieldStyle(.roundedBorder).autocorrectionDisabled()
                TextField("Token", text: $token)
                    .textFieldStyle(.roundedBorder).autocorrectionDisabled()
            }
            .padding()
        }
    }
}
