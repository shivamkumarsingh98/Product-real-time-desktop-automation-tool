import SwiftUI

/// Minimal clean-room macOS menu bar shell placeholder (M11 native packaging target).
@main
struct DeskPilotApp: App {
    @State private var activeMode = "simulate"

    var body: some Scene {
        MenuBarExtra("DeskPilot", systemImage: "cursorarrow.click.2") {
            Text("DeskPilot (Clean-Room macOS Shell)")
                .font(.headline)
            Divider()
            Picker("Mode", selection: $activeMode) {
                Text("Simulate").tag("simulate")
                Text("Silent").tag("silent")
                Text("Control").tag("control")
                Text("Coach").tag("coach")
            }
            Divider()
            Button("Quit DeskPilot") {
                NSApplication.shared.terminate(nil)
            }
        }
    }
}
