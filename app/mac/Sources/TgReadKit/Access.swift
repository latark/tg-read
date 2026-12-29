import Foundation

/// Режим доступа ассистентов. Хранится в файле root: сменить его без пароля администратора нельзя.
public enum AccessMode: String, CaseIterable, Identifiable, Sendable {
    case read, write, full

    public var id: String { rawValue }

    /// Незнакомое значение служба понимает как чтение.
    public init(service: String?) { self = service.flatMap(Self.init(rawValue:)) ?? .read }

    /// Команда для osascript: системное окно с паролем и запись режима. Из данных снаружи в строку ничего не попадает, а env -i не
    /// пускает к root переменные приложения: OPENSSL_CONF и подобные загрузили бы туда чужой код.
    public var script: String {
        "do shell script \"/usr/bin/env -i PATH=/usr/bin:/bin "
            + "/usr/local/opt/tg-readd/bin/tg-readd access \(rawValue) --confirmed\" "
            + "with prompt \"\(Words.accessPrompt(self))\" with administrator privileges"
    }

    public enum Outcome: Equatable, Sendable { case saved, cancelled, failed }

    /// Отмену osascript сообщает номером -128, текст вокруг него зависит от языка системы.
    public static func outcome(code: Int32, errors: String) -> Outcome {
        code == 0 ? .saved : errors.contains("(-128)") ? .cancelled : .failed
    }
}
