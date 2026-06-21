import SwiftUI

struct ContentView: View {
    @StateObject private var relay = RelayClient()

    // Cloud relay: works from anywhere over the internet (cellular or Wi-Fi).
    // `host` is your deployed relay domain; `token` is the shared RELAY_TOKEN.
    @AppStorage("host") private var host = "vimsg-relay-964f0c.fly.dev"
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
                TextField("Relay domain", text: $host)
                    .textFieldStyle(.roundedBorder).autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                TextField("Token", text: $token)
                    .textFieldStyle(.roundedBorder).autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
            }
            .padding()
        }
    }
}
