import Foundation

/// Модель и программа, через которую ею пользуются. Состояние сообщает tg_connect.py.
public struct Model: Decodable, Equatable, Identifiable, Sendable {
    public enum ID: String, Decodable, CaseIterable, Sendable { case claude, desktop, codex, antigravity, gemini, kimi }
    public enum State: String, Decodable, Sendable { case connected, available, conflict, missing }

    public let id: ID
    public let state: State
    public let note: String

    public init(id: ID, state: State, note: String = "") {
        self.id = id
        self.state = state
        self.note = note
    }

    /// Ответ `tg_connect.py list --json`: установленные сверху. Приложения Claude нет — его строка не нужна:
    /// Claude уже есть в списке. У Gemini две программы: показываем найденные, а если нет ни одной —
    /// одну строку на обе.
    public static func list(_ data: Data) -> [Model]? {
        struct Reply: Decodable { let models: [Model] }
        guard var all = try? JSONDecoder().decode(Reply.self, from: data).models else { return nil }
        let gemini = all.contains { $0.id == .gemini && $0.state != .missing }
        all.removeAll { $0.state == .missing && $0.id == .desktop }
        all.removeAll { $0.state == .missing && ($0.id == .gemini || $0.id == .antigravity && gemini) }
        return all.filter { $0.state != .missing } + all.filter { $0.state == .missing }
    }
}

public enum Tint {
    /// Номер цвета для каждого аккаунта: зависит от имени, а у соседей по списку не повторяется, пока цветов хватает.
    public static func numbers(_ names: [String], of count: Int) -> [String: Int] {
        var result: [String: Int] = [:]
        for name in names {
            var n = name.unicodeScalars.reduce(0) { ($0 * 31 + Int($1.value)) % 1_000_003 } % count
            if result.count < count {
                while result.values.contains(n) { n = (n + 1) % count }
            }
            result[name] = n
        }
        return result
    }
}
