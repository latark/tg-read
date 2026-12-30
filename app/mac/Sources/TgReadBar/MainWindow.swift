import SwiftUI
import TgReadKit

struct MainWindow: View {
    let model: AppModel

    var body: some View {
        VStack(spacing: 0) {
            Picker("Вкладка", selection: Binding(get: { model.tab }, set: { model.tab = $0 })) {
                Text(Words.overview).tag(AppModel.Tab.overview)
                Text(Words.history).tag(AppModel.Tab.history)
            }
            .pickerStyle(.segmented).labelsHidden().fixedSize()
            .padding(.vertical, 12)
            switch model.tab {
            case .overview: overview
            case .history: history
            }
        }
        .frame(minWidth: 480, minHeight: 420)
        .task { await model.loadModels() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.loadModels() }  // могли поставить программу или убрать мешавший файл
        }
    }

    private var overview: some View {
        Form {
            state
            if let accounts = model.snapshot.status?.accounts, !accounts.isEmpty { section(accounts) }
            if model.snapshot.status != nil || model.changing != nil { access }
            models
            Section {
                Toggle(
                    "Открывать при входе в систему",
                    isOn: Binding(get: { model.launchAtLogin }, set: { model.setLaunchAtLogin($0) }))
            }
        }
        .formStyle(.grouped)
    }

    /// Раз в минуту — ради «5 мин назад» и смены дня. Время передаётся строкам значением: иначе SwiftUI считает их прежними и не обновляет.
    private var history: some View {
        TimelineView(.everyMinute) { _ in
            let time = Date()
            Form {
                if !model.activity.now.isEmpty { now(time) }
                ForEach(model.activity.byDay(first: model.shown)) { day in
                    Section(Words.day(day.id, now: time)) { ForEach(day.readings) { row($0, time) } }
                }
                Section {
                    if model.activity.recent.isEmpty { Text(Words.historyEmpty).foregroundStyle(.secondary) }
                    if model.activity.recent.count > model.shown {
                        Button(Words.historyMore) { model.shown += AppModel.page }
                    }
                } footer: {
                    Note(Words.historyNote)
                }
            }
            .formStyle(.grouped)
        }
        .onDisappear { model.shown = AppModel.page }
        // Закрытие окна onDisappear не вызывает
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.willCloseNotification)) {
            if ($0.object as? NSWindow)?.title == "TG-Read" { model.shown = AppModel.page }
        }
    }

    private func row(_ r: Reading, _ time: Date) -> some View {
        ReadingRow(
            reading: r, now: time, accounts: model.snapshot.status?.accounts ?? [], open: model.opened == r.id,
            copied: model.copied == r.id, toggle: { model.toggleDetails(r) }, copy: { model.copy(r) })
    }

    private var health: Health { model.snapshot.health }

    private var state: some View {
        Section {
            Row(symbol: Words.symbol(health), color: color, title: Words.title(health), hint: Words.hint(health)) {
                action
            }
            if model.updateReady {
                Row(
                    symbol: "arrow.down.circle", color: .accentColor, title: "Вышла новая версия",
                    hint: "Повторите установку: обновятся и служба, и приложение."
                ) { Link("Как обновить", destination: Self.readme) }
            }
            if let notice = model.notice {
                Text(notice).foregroundStyle(.secondary)
            }
        }
    }

    private func section(_ accounts: [ServiceStatus.Account]) -> some View {
        let tints = Tint.numbers(accounts.map(\.name), of: Avatar.colors.count)
        return Section {
            ForEach(accounts) { a in
                AccountRow(
                    account: a, tint: tints[a.name] ?? 0,
                    isMain: accounts.count > 1 && a.name == model.snapshot.mainAccount,
                    makeMain: model.snapshot.canBeMain(a) ? { model.setMain(a.name) } : nil)
            }
            if model.snapshot.mainLost {
                Label(Words.accountMainLost, systemImage: "exclamationmark.triangle").foregroundStyle(.secondary)
            }
            if let notice = model.accountNotice { Text(notice).foregroundStyle(.secondary) }
        } header: {
            Text("Аккаунты")
        } footer: {
            if accounts.count > 1 { Note(Words.accountMain) }
        }
    }

    /// Вкладки только показывают, что входит в режим. Меняет его отдельная кнопка.
    private var access: some View {
        let canSwitch = model.snapshot.status?.canSwitchAccess ?? false
        let (viewed, current) = (model.viewed ?? model.access, model.access)
        return Section {
            Picker("Режим", selection: Binding(get: { viewed }, set: { model.look(at: $0) })) {
                ForEach(AccessMode.allCases) { Text(Words.access($0)).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .disabled(model.changing != nil)
            VStack(alignment: .leading, spacing: 10) {
                ForEach(Words.abilities) { AbilityRow(ability: $0, allowed: $0.allowed(in: viewed)) }
            }
            .padding(.vertical, 2)
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(
                        model.changing == nil
                            ? Words.accessState(viewed: viewed, current: current, canSwitch: canSwitch)
                            : Words.accessChanging
                    )
                    .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 12)
                    if model.changing != nil {
                        ProgressView().controlSize(.small).accessibilityLabel("Меняется")
                    } else if viewed != current, canSwitch {
                        Button("Включить…") { model.setAccess(viewed) }
                    }
                }
                if let notice = model.accessNotice { Text(notice).foregroundStyle(.red) }
            }
            if model.snapshot.status != nil, !canSwitch {
                LabeledContent(Words.accessOld) { Link("Как обновить", destination: Self.readme) }
            }
        } header: {
            Text("Доступ ассистентов")
        } footer: {
            Note(Words.never)
        }
        .onDisappear { model.viewed = nil }
    }

    private static let readme = URL(string: "https://github.com/latark/tg-read#readme")!

    private var color: Color {
        switch health {
        case .ready: .green
        case .connecting, .stopped, .neverStarted, .loggedOut, .notInstalled: .secondary
        case .offline: .orange
        case .gaveUp, .silent, .needsLogin: .red
        }
    }

    @ViewBuilder private var action: some View {
        switch health {
        case .stopped:
            Button(model.starting ? "Запускается…" : "Запустить") { model.startService() }.disabled(model.starting)
        case .neverStarted:
            Button("Войти…") { model.terminal(.setup) }
        case .silent:
            Button("Перезапустить…") { model.terminal(.restart) }
        case .needsLogin, .loggedOut:
            Button("Войти по QR-коду…") { model.terminal(.login) }
        case .gaveUp:
            HStack {
                Button("Журнал") { model.openLog() }
                Button("Запустить снова…") { model.terminal(.reset) }
            }
        case .notInstalled:
            Link("Как установить", destination: Self.readme)
        case .connecting, .offline, .ready:
            EmptyView()
        }
    }

    private func now(_ time: Date) -> some View {
        Section("Сейчас") {
            ForEach(model.activity.now) { r in
                Row(
                    symbol: "text.bubble.fill", color: .accentColor, title: Words.doing(r),
                    hint: Words.hint(r, now: time))
            }
        }
    }

    private var models: some View {
        Section {
            ForEach(model.models ?? []) { m in
                ModelRow(
                    item: m, fresh: model.justConnected.contains(m.id), busy: model.connecting == m.id,
                    locked: model.connecting != nil
                ) { model.setModel(m.id, connected: $0) }
            }
            if model.modelsFailed { Text(Words.modelsUnknown).foregroundStyle(.secondary) }
            if let notice = model.modelNotice { Text(notice).foregroundStyle(.red) }
        } header: {
            Text("Модели")
        } footer: {
            Note("Прочитанные сообщения попадут в модель, которая их читает.")
        }
    }
}

/// Пояснение под разделом.
struct Note: View {
    let text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text).font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.leading)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Круг с первой буквой имени.
struct Avatar: View {
    let name: String
    let tint: Int

    /// Белая буква читается на каждом из них в светлой и тёмной теме.
    static let colors: [Color] = [
        Color(red: 0.11, green: 0.42, blue: 0.80), Color(red: 0.72, green: 0.24, blue: 0.16),
        Color(red: 0.13, green: 0.50, blue: 0.30), Color(red: 0.50, green: 0.28, blue: 0.75),
        Color(red: 0.70, green: 0.20, blue: 0.45), Color(red: 0.06, green: 0.47, blue: 0.53),
        Color(red: 0.60, green: 0.38, blue: 0.08), Color(red: 0.35, green: 0.40, blue: 0.48),
    ]

    var body: some View {
        Text(name.first.map { String($0).uppercased() } ?? "?")
            .font(.headline).foregroundStyle(.white)
            .frame(width: 32, height: 32)
            .background(Self.colors[tint % Self.colors.count], in: Circle())
            .accessibilityHidden(true)
    }
}

struct AccountRow: View {
    let account: ServiceStatus.Account
    let tint: Int
    let isMain: Bool
    let makeMain: (() -> Void)?

    var body: some View {
        HStack(spacing: 10) {
            Avatar(name: Words.accountTitle(account), tint: tint)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(Words.accountTitle(account)).font(.headline).lineLimit(1)
                    if isMain {
                        Text("основной")
                            .font(.caption).foregroundStyle(.secondary).fixedSize()
                            .padding(.horizontal, 6).padding(.vertical, 1)
                            .background(.quaternary, in: Capsule())
                            .help(Words.accountMain)
                    }
                }
                Text(Words.accountHint(account)).font(.callout).foregroundStyle(.secondary).lineLimit(1)
                    .truncationMode(.middle)
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 12)
            if let makeMain {
                Button("Сделать основным", action: makeMain).controlSize(.small).fixedSize()
                    .accessibilityLabel(
                        "Сделать основным: \(Words.accountTitle(account)), \(Words.accountHint(account))")
            }
            HStack(spacing: 6) {
                Circle().fill(color).frame(width: 8, height: 8).accessibilityHidden(true)
                Text(Words.accountState(account)).foregroundStyle(.secondary)
            }
            .fixedSize()
        }
    }

    private var color: Color { account.authLost != nil ? .red : account.online == false ? .orange : .green }
}

struct AbilityRow: View {
    let ability: Ability
    let allowed: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: allowed ? "checkmark.circle.fill" : "xmark.circle")
                .foregroundStyle(allowed ? Color.green : .secondary).accessibilityLabel(allowed ? "Можно" : "Нельзя")
            VStack(alignment: .leading, spacing: 2) {
                Text(ability.title).foregroundStyle(allowed ? .primary : .secondary)
                if allowed, let note = ability.note { Text(note).font(.callout).foregroundStyle(.secondary) }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}

struct ModelRow: View {
    let item: Model
    let fresh: Bool
    let busy: Bool
    let locked: Bool
    let change: (Bool) -> Void

    var body: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(Words.model(item.id).title)
                Text(Words.modelHint(item, justConnected: fresh))
                    .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 12)
            if busy { ProgressView().controlSize(.small).accessibilityLabel("Меняется") }
            action
        }
        .opacity(item.state == .missing ? 0.55 : 1)
    }

    @ViewBuilder private var action: some View {
        switch item.state {
        case .available: Button("Подключить") { change(true) }.disabled(locked)
        case .connected:
            Menu("Подключено") { Button("Отключить") { change(false) } }.fixedSize().disabled(locked)
        case .conflict: EmptyView()
        case .missing: Text("не установлен").foregroundStyle(.secondary)
        }
    }
}

/// Законченное чтение; нажатие открывает подробности.
struct ReadingRow: View {
    let reading: Reading
    let now: Date
    let accounts: [ServiceStatus.Account]
    let open: Bool
    let copied: Bool
    let toggle: () -> Void
    let copy: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button(action: toggle) {
                Row(
                    symbol: reading.ok == false ? "exclamationmark.circle" : "clock", color: .secondary,
                    title: Words.done(reading), hint: Words.hint(reading, now: now)
                ) {
                    Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
                        .rotationEffect(.degrees(open ? 90 : 0)).accessibilityHidden(true)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(open ? "Подробности открыты" : "Подробности скрыты")
            if open { details.padding(.leading, 34) }
        }
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Words.facts(reading, accounts: accounts), id: \.0) { name, value in
                LabeledContent(name) { Text(value).textSelection(.enabled).multilineTextAlignment(.trailing) }
            }
            if reading.why?.isEmpty == false { Note(Words.purposeNote) }
            if reading.resume != nil {
                Button(copied ? Words.copied : Words.copyCommand, action: copy)
                if copied { Note(Words.copiedNote) }
            }
        }
        .font(.callout)
    }
}

/// Значок, заголовок, пояснение и действие справа.
struct Row<Action: View>: View {
    let symbol: String
    let color: Color
    let title: String
    let hint: String?
    @ViewBuilder var action: () -> Action

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: symbol).foregroundStyle(color).font(.title3).frame(width: 24).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).lineLimit(2)
                if let hint {
                    Text(hint).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 12)
            action()
        }
    }
}

extension Row where Action == EmptyView {
    init(symbol: String, color: Color, title: String, hint: String?) {
        self.init(symbol: symbol, color: color, title: title, hint: hint) { EmptyView() }
    }
}
