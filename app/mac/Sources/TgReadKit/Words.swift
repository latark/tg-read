import Foundation

/// Всё, что видит человек: состояния и действия простыми словами, без кодов и команд.
public enum Words {
    public static func title(_ h: Health) -> String {
        switch h {
        case .notInstalled: "Служба не установлена"
        case .neverStarted, .loggedOut: "Вход не выполнен"
        case .stopped: "Служба остановлена"
        case .gaveUp: "Служба остановилась после нескольких сбоев"
        case .silent: "Служба не отвечает"
        case .connecting: "Подключается к Telegram"
        case .needsLogin(let names):
            names.count > 1
                ? "Telegram просит войти заново: \(names.joined(separator: ", "))" : "Telegram просит войти заново"
        case .offline: "Нет связи с Telegram"
        case .ready: "Подключено к Telegram"
        }
    }

    public static func hint(_ h: Health, now: Date = Date()) -> String? {
        switch h {
        case .notInstalled: "Служба хранит ключ входа и пропускает только то, что вы разрешили."
        case .neverStarted: "Понадобятся телефон, где открыт Telegram, и ключ приложения с сайта my.telegram.org."
        case .loggedOut: "Вы вышли из Telegram. Для входа понадобится телефон, где он открыт."
        case .stopped: "Пока она остановлена, ассистенты не могут читать чаты."
        case .gaveUp: "Причина записана в журнале."
        case .silent: "Подождите минуту. Если не пройдёт, перезапустите её."
        case .connecting: nil
        case .needsLogin: "Вход завершён в Telegram или устарел."
        case .offline(let since):
            "Связь восстановится сама" + (since.map { ", её нет \(age($0, now: now))" } ?? "") + "."
        case .ready: nil
        }
    }

    /// Режим доступа: что разрешено ассистентам. Незнакомое значение служба понимает как чтение.
    public static func access(_ mode: String?) -> (title: String, hint: String) {
        switch mode {
        case "write":
            (
                "Чтение и сообщения",
                "Ассистенты могут писать от вашего имени. Первое сообщение в новый чат подтверждаете вы."
            )
        case "full":
            (
                "Полный доступ",
                "Ассистенты могут писать, удалять сообщения и управлять группами. Удаление и группы подтверждаете вы."
            )
        default:
            ("Только чтение", "Отправить, удалить или отметить прочитанным ассистенты не могут.")
        }
    }

    /// Нет файла шага. Служба уже знает режимы, а файла нет — её поставил прежний установщик, и обновление нужно повторить.
    public static func missing(_ step: String, access: String?) -> String {
        step == "access" && access != nil
            ? "Режимы доступа поставились не полностью. Запустите обновление службы ещё раз."
            : "Для этого нужна новая версия службы."
    }

    public static func symbol(_ h: Health) -> String {
        switch h {
        case .ready: "checkmark.circle.fill"
        case .connecting: "arrow.triangle.2.circlepath"
        case .offline: "wifi.slash"
        case .stopped, .neverStarted, .loggedOut, .notInstalled: "pause.circle.fill"
        case .gaveUp, .silent, .needsLogin: "exclamationmark.triangle.fill"
        }
    }

    /// Значок строки меню: читает — закрашен, ждёт — контур, нужна помощь — знак внимания.
    public static func menuSymbol(_ h: Health, working: Bool) -> String {
        if h.isProblem { return "exclamationmark.bubble" }
        return working ? "text.bubble.fill" : "text.bubble"
    }

    public static func summary(_ h: Health, _ now: [Reading]) -> String {
        h.isProblem || now.isEmpty ? title(h) : doing(now[0])
    }

    static let actions: [String: (doing: String, done: String)] = [
        "history": ("Читает", "Чтение"), "context": ("Читает", "Чтение"),
        "pinned": ("Читает закреплённые", "Закреплённые"),
        "comments": ("Читает комментарии", "Комментарии"), "search": ("Ищет сообщения", "Поиск сообщений"),
        "unread": ("Читает непрочитанное", "Непрочитанное"), "mentions": ("Смотрит упоминания", "Упоминания"),
        "download": ("Скачивает вложения", "Вложения"), "watch": ("Следит за чатом", "Слежение за чатом"),
        "profile": ("Смотрит профиль", "Профиль"), "who": ("Смотрит реакции", "Реакции"),
        "find": ("Ищет публичные чаты", "Поиск публичных чатов"), "posts": ("Ищет посты каналов", "Поиск постов"),
        "chats": ("Смотрит список чатов", "Список чатов"), "folders": ("Смотрит папки", "Папки"),
        "topics": ("Смотрит темы", "Темы"), "saved": ("Читает Избранное", "Избранное"),
        "drafts": ("Смотрит черновики", "Черновики"), "scheduled": ("Смотрит отложенные", "Отложенные"),
        "contacts": ("Смотрит контакты", "Контакты"), "blocked": ("Смотрит заблокированных", "Заблокированные"),
        "calls": ("Смотрит звонки", "Звонки"), "admin-log": ("Смотрит журнал админов", "Журнал админов"),
        "stats": ("Смотрит статистику", "Статистика"), "privacy": ("Смотрит приватность", "Приватность"),
        "folder-link": ("Смотрит папку по ссылке", "Папка по ссылке"),
        "quick-replies": ("Смотрит быстрые ответы", "Быстрые ответы"),
        "stickers": ("Смотрит стикеры", "Стикеры"), "stories": ("Смотрит истории", "Истории"),
        "send": ("Отправляет сообщение", "Отправка"), "edit": ("Правит сообщение", "Правка"),
        "react": ("Ставит реакцию", "Реакция"), "mark-read": ("Отмечает прочитанным", "Отметка «прочитано»"),
        "draft": ("Сохраняет черновик", "Черновик"), "delete": ("Удаляет сообщения", "Удаление"),
        "pin": ("Закрепляет сообщение", "Закрепление"), "unpin": ("Открепляет сообщение", "Открепление"),
        "group": ("Меняет группу", "Изменение группы"),
        "status": ("Проверяет связь", "Проверка связи"), "accounts": ("Смотрит аккаунты", "Аккаунты"),
    ]

    public static func doing(_ r: Reading) -> String { phrase(actions[r.cmd]?.doing ?? "Читает", r) }
    public static func done(_ r: Reading) -> String { phrase(actions[r.cmd]?.done ?? "Чтение", r) }
    private static func phrase(_ what: String, _ r: Reading) -> String {
        r.chat.isEmpty ? what : "\(what): «\(r.chat)»"
    }

    public static func details(_ r: Reading, now: Date = Date()) -> String {
        var parts = [r.by.isEmpty ? "запуск из терминала" : r.by]
        if let ended = r.ended {
            parts.append(ago(ended, now: now))
            if r.ok == false { parts.append("не удалось") }
        } else {
            parts.append("идёт \(age(r.started, now: now))")
        }
        return parts.joined(separator: " · ")
    }

    public static func ago(_ t: Double, now: Date = Date()) -> String {
        now.timeIntervalSince1970 - t < 60 ? "только что" : "\(age(t, now: now)) назад"
    }

    public static func age(_ t: Double, now: Date = Date()) -> String {
        // Предел: время в файле может быть любым, а Int из слишком большого числа роняет приложение
        let s = Int(min(max(0, now.timeIntervalSince1970 - t), 1e11))
        if s < 60 { return "меньше минуты" }
        if s < 3600 { return "\(s / 60) мин" }
        if s < 86400 { return "\(s / 3600) ч" }
        return "\(s / 86400) дн"
    }
}
