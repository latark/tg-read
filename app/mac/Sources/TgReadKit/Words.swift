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

    public static func access(_ mode: AccessMode) -> String {
        switch mode {
        case .read: "Чтение"
        case .write: "Чтение и запись"
        case .full: "Полный доступ"
        }
    }

    /// Что могут ассистенты: с какого режима и что при этом подтверждает человек.
    public static let abilities: [Ability] = [
        Ability(.read, "Читать чаты, искать, скачивать вложения"),
        Ability(
            .write, "Писать от вашего имени, ставить реакции, сохранять черновики",
            "Если вы в этот чат ещё не писали, понадобится ваше подтверждение."),
        Ability(
            .write, "Править ваши сообщения, а в каналах, где вы админ, — и чужие посты",
            "Если вы в этот чат ещё не писали, понадобится ваше подтверждение."),
        Ability(.write, "Отмечать чаты прочитанными"),
        Ability(.full, "Удалять и закреплять сообщения", "Каждый раз — с вашим подтверждением."),
        Ability(
            .full, "Управлять группами и каналами: участники, админы, название, создание, вступление и выход",
            "Каждый раз — с вашим подтверждением."),
    ]

    public static let never =
        "Ни в одном режиме ассистенты не могут отправлять файлы, удалять чаты целиком, платить и видеть коды входа в Telegram."

    public static func accessState(viewed: AccessMode, current: AccessMode, canSwitch: Bool) -> String {
        if viewed == current { return "Этот режим включён." }
        return "Сейчас включён режим «\(access(current))»."
            + (canSwitch ? " Для смены нужен пароль администратора." : "")
    }

    /// Текст системного окна с паролем: какой режим включается и что это значит.
    public static func accessPrompt(_ mode: AccessMode) -> String {
        switch mode {
        case .read: "TG-Read включит режим «Чтение»: ассистенты смогут только читать чаты."
        case .write: "TG-Read включит режим «Чтение и запись»: ассистенты смогут писать от вашего имени."
        case .full:
            "TG-Read включит режим «Полный доступ»: ассистенты смогут писать от вашего имени, удалять сообщения и управлять группами."
        }
    }

    public static let accessChanging = "Режим меняется, текущее чтение прервётся."
    public static let accessOld = "Чтобы менять доступ здесь, обновите службу."
    public static let accessFailed = "Доступ не изменился. Попробуйте ещё раз."
    public static let accessNotApplied = "Доступ сохранён, но служба не перезапустилась."
    public static let stepMissing = "Для этого нужна новая версия службы."

    public static func accountTitle(_ a: ServiceStatus.Account) -> String {
        a.account.flatMap { $0.isEmpty ? nil : $0 } ?? a.name
    }

    /// Ник и имя аккаунта в tg-read: по ним различаются двое с одинаковым именем.
    public static func accountHint(_ a: ServiceStatus.Account) -> String {
        a.username.flatMap { $0.isEmpty ? nil : "@\($0) · \(a.name)" } ?? a.name
    }

    public static func accountState(_ a: ServiceStatus.Account) -> String {
        a.authLost != nil ? "нужен вход" : a.online == false ? "нет связи" : "подключён"
    }

    public static let accountMain = "Если вы не назвали аккаунт, ассистент работает с основным."
    public static let accountMainLost =
        "Выбранного основного аккаунта больше нет. Выберите другой: до этого ассистент читает первый из списка, а писать не может."
    public static let accountMainFailed = "Основной аккаунт не изменился: не удалось сохранить выбор."

    public static func model(_ id: Model.ID) -> (title: String, program: String) {
        switch id {
        case .claude: ("Claude", "Claude Code")
        case .desktop: ("Claude", "Приложение Claude")
        case .codex: ("ChatGPT", "Приложение ChatGPT и Codex")
        case .antigravity: ("Gemini", "Antigravity CLI")
        case .gemini: ("Gemini", "Gemini CLI")
        case .kimi: ("Kimi", "Kimi Code")
        }
    }

    public static func modelHint(_ m: Model, justConnected: Bool) -> String {
        if m.id == .antigravity, m.state == .missing { return "Antigravity CLI или Gemini CLI" }
        let program = model(m.id).program
        if m.state == .conflict { return m.note.isEmpty ? program : "\(program). \(m.note)" }
        return m.state == .connected && justConnected ? "\(program). \(afterConnect(m.id))" : program
    }

    static func afterConnect(_ id: Model.ID) -> String {
        switch id {
        case .desktop: "Закройте Claude полностью (⌘Q) и откройте снова."
        case .codex: "Перезапустите ChatGPT, а в терминале откройте новый сеанс."
        default: "Откройте новый сеанс."
        }
    }

    public static let modelsUnknown = "Не получилось узнать, какие программы установлены."
    public static let modelFailed = "Не получилось. Попробуйте ещё раз."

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

    public static func details(_ r: Reading, now: Date = Date(), _ calendar: Calendar = .current) -> String {
        // Прежние версии tg-read не узнавали ассистента: без имени программы там неизвестно, кто запускал
        var parts = !r.by.isEmpty ? [r.by] : r.why == nil ? [] : ["запуск из терминала"]
        if let ended = r.ended {
            if r.times > 1 { parts.append("подряд: \(r.times)") }
            parts.append(when(ended, now: now, calendar))
            if r.ok == false { parts.append("не удалось") }
        } else {
            parts.append("идёт \(age(r.started, now: now))")
        }
        return parts.joined(separator: " · ")
    }

    /// Цель и строка о запуске под названием чтения.
    public static func hint(_ r: Reading, now: Date = Date()) -> String {
        // Цель пишет ассистент: у запуска из терминала и у записей прежних версий её и не ждут
        let missing = r.why?.isEmpty == true && !r.by.isEmpty ? noPurpose : ""
        return [r.why ?? "", missing, details(r, now: now)].filter { !$0.isEmpty }.joined(separator: "\n")
    }

    static let noPurpose = "Цель не указана"
    public static let purposeNote = "Цель записал сам ассистент."
    public static let copyCommand = "Скопировать команду"
    public static let copied = "Скопировано"
    public static let copiedNote = "Вставьте её в Терминал: откроется чат, из которого запускали чтение."

    /// Подробности чтения: подпись и значение.
    public static func facts(
        _ r: Reading, accounts: [ServiceStatus.Account], home: String = NSHomeDirectory(), zone: TimeZone = .current
    ) -> [(String, String)] {
        var out: [(String, String)] = []
        if !r.account.isEmpty {
            let title = accounts.first { $0.name == r.account }.map(accountTitle) ?? r.account
            out.append(("Аккаунт", title == r.account ? title : "\(title) · \(r.account)"))
        }
        let f = DateFormatter()
        f.locale = Locale(identifier: "ru_RU")
        f.timeZone = zone
        f.dateFormat = "d MMMM, HH:mm:ss"
        let began = f.string(from: Date(timeIntervalSince1970: r.started))
        out.append((r.times > 1 ? "Последнее начато" : "Начато", began))
        if let ended = r.ended { out.append(("Длилось", length(ended - r.started))) }
        if !r.folder.isEmpty {
            let inHome = r.folder == home || r.folder.hasPrefix(home + "/")
            out.append(("Папка", inHome ? "~" + r.folder.dropFirst(home.count) : r.folder))
        }
        return out
    }

    public static let overview = "Обзор"
    public static let history = "История"
    public static let historyEmpty = "Чтений не было."
    public static let historyMore = "Показать ещё"
    public static let historyNote = "Чтения за последние 7 дней. Список хранится только на этом Mac."

    /// Заголовок дня в «Истории».
    public static func day(_ day: Date, now: Date = Date(), _ calendar: Calendar = .current) -> String {
        if calendar.isDate(day, inSameDayAs: now) { return "Сегодня" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
            calendar.isDate(day, inSameDayAs: yesterday)
        {
            return "Вчера"
        }
        return format(day, "d MMMM", calendar)
    }

    /// Сегодня — сколько прошло, раньше — часы: день уже стоит в заголовке.
    static func when(_ t: Double, now: Date, _ calendar: Calendar) -> String {
        let date = Date(timeIntervalSince1970: min(max(0, t), 1e11))
        return calendar.isDate(date, inSameDayAs: now) ? ago(t, now: now) : format(date, "HH:mm", calendar)
    }

    private static func format(_ date: Date, _ pattern: String, _ calendar: Calendar) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "ru_RU")
        f.timeZone = calendar.timeZone
        f.dateFormat = pattern
        return f.string(from: date)
    }

    static func length(_ seconds: Double) -> String {
        let s = Int(min(max(0, seconds), 1e11))
        if s < 1 { return "меньше секунды" }
        if s < 60 { return "\(s) с" }
        return s < 3600 ? "\(s / 60) мин \(s % 60) с" : "\(s / 3600) ч \(s % 3600 / 60) мин"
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
