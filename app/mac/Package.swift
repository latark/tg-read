// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "TgReadBar",
    platforms: [.macOS(.v14)],
    targets: [
        // Состояние службы, список чтений, настройки ассистентов — без интерфейса, под тестами.
        .target(name: "TgReadKit"),
        // Значок в строке меню и окно.
        .executableTarget(name: "TgReadBar", dependencies: ["TgReadKit"]),
        .testTarget(name: "TgReadKitTests", dependencies: ["TgReadKit"]),
    ]
)
