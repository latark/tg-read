import Foundation

/// Настройка MCP-сервера для ассистента: что вставить и куда.
public enum Assistant: String, CaseIterable, Identifiable, Sendable {
    case claude = "Claude Desktop"
    case codex = "Codex и ChatGPT"
    case cursor = "Cursor"
    case vscode = "VS Code"

    public var id: String { rawValue }

    public var place: String {
        switch self {
        case .claude: "Настройки → Для разработчиков → Изменить конфигурацию"
        case .codex: "Файл ~/.codex/config.toml"
        case .cursor: "Файл ~/.cursor/mcp.json"
        case .vscode: "Команда «MCP: Open User Configuration»"
        }
    }

    public func config(uv: String, server: String) -> String {
        // Без настроек uv из папки, где открыт ассистент: чужой проект подставил бы через uv.toml свой адрес загрузки
        let folder = (server as NSString).deletingLastPathComponent
        let args = ["run", "--quiet", "--no-config", "--directory", folder, "--locked", "--script", server]
        switch self {
        case .claude, .cursor:
            return Self.json(["mcpServers": ["tg-read": ["command": uv, "args": args]]])
        case .vscode:
            return Self.json(["servers": ["tg-read": ["type": "stdio", "command": uv, "args": args] as [String: Any]]])
        case .codex:
            // Строка JSON — годная строка TOML
            return "[mcp_servers.tg-read]\ncommand = \(Self.quoted(uv))\n"
                + "args = [\(args.map(Self.quoted).joined(separator: ", "))]\ntool_timeout_sec = 300\n"
        }
    }

    static func json(_ value: Any) -> String {
        let data = try? JSONSerialization.data(
            withJSONObject: value, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        return data.map { String(decoding: $0, as: UTF8.self) } ?? ""
    }

    static func quoted(_ s: String) -> String {
        let data = try? JSONSerialization.data(
            withJSONObject: s, options: [.fragmentsAllowed, .withoutEscapingSlashes])
        return data.map { String(decoding: $0, as: UTF8.self) } ?? "\"\""
    }

    /// uv ставят в разные места, а PATH терминала приложению с окном не виден.
    public static func findUV(home: String = NSHomeDirectory()) -> String? {
        ["\(home)/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", "\(home)/.cargo/bin/uv"]
            .first { FileManager.default.isExecutableFile(atPath: $0) }
    }
}
