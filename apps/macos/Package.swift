// swift-tools-version: 5.10
import PackageDescription

let package = Package(
    name: "DeskPilotMacOS",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "DeskPilotApp", targets: ["DeskPilotApp"])
    ],
    targets: [
        .executableTarget(
            name: "DeskPilotApp",
            path: "Sources/DeskPilotApp"
        )
    ]
)
