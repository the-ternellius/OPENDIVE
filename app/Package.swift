// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "OPENDIVE",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "OPENDIVE",
            path: "Sources/OPENDIVE",
            linkerSettings: [
                .linkedFramework("Carbon"),
                .linkedFramework("Speech"),
                .linkedFramework("AVFoundation"),
            ]
        )
    ]
)
