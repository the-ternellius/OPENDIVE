// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "OPENDIVE",
    platforms: [.macOS(.v14)],
    targets: [
        .target(name: "ObjCCatch", path: "Sources/ObjCCatch"),
        .executableTarget(
            name: "OPENDIVE",
            dependencies: ["ObjCCatch"],
            path: "Sources/OPENDIVE",
            linkerSettings: [
                .linkedFramework("Carbon"),
                .linkedFramework("Speech"),
                .linkedFramework("AVFoundation"),
            ]
        ),
        .testTarget(name: "OPENDIVETests", dependencies: ["OPENDIVE"], path: "Tests/OPENDIVETests")
    ]
)
