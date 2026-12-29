import SwiftUI
import TgReadKit

struct MainWindow: View {
    @Bindable var model: AppModel

    var body: some View {
        Form {
            state
            if !model.activity.now.isEmpty { now }
            if let accounts = model.snapshot.status?.accounts, !accounts.isEmpty { section(accounts) }
            if model.snapshot.status != nil || model.changing != nil { access }
            models
            recent
            Section {
                DisclosureGroup("Другие программы") { others }
            }
            Section {
                Toggle(
                    "Открывать при входе в систему",
                    isOn: Binding(get: { model.launchAtLogin }, set: { model.setLaunchAtLogin($0) }))
            }
        }
        .formStyle(.grouped)
        .frame(minWidth: 480, minHeight: 420)
        .task { await model.loadModels() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.loadModels() }  // могли поставить программу или убрать мешавший файл
        }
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
                AccountRow(account: a, tint: tints[a.name] ?? 0, showDefault: accounts.count > 1)
            }
        } header: {
            Text("Аккаунты")
        } footer: {
            if accounts.count > 1, accounts.contains(where: { $0.isDefault == true }) { Note(Words.accountDefault) }
        }
    }

    private var access: some View {
        let canSwitch = model.snapshot.status?.canSwitchAccess ?? false
        return Section("Доступ ассистентов") {
            VStack(alignment: .leading, spacing: 10) {
                Picker("Доступ ассистентов", selection: Binding(get: { model.access }, set: { model.setAccess($0) })) {
                    ForEach(AccessMode.allCases) { Text(Words.access($0).title).tag($0) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .disabled(model.changing != nil || !canSwitch)
                HStack(alignment: .firstTextBaseline) {
                    Text(Words.access(model.access).hint + (model.changing == nil ? "" : " " + Words.accessChanging))
                        .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 12)
                    if model.changing != nil { ProgressView().controlSize(.small).accessibilityLabel("Меняется") }
                }
                if let notice = model.accessNotice { Text(notice).foregroundStyle(.red) }
            }
            if model.snapshot.status != nil, !canSwitch {
                LabeledContent(Words.accessOld) { Link("Как обновить", destination: Self.readme) }
            }
        }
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

    private var now: some View {
        Section("Сейчас") {
            ForEach(model.activity.now) { r in
                Row(symbol: "text.bubble.fill", color: .accentColor, title: Words.doing(r), hint: Words.details(r))
            }
        }
    }

    private var recent: some View {
        Section("Недавно") {
            if model.activity.recent.isEmpty {
                Text("Здесь появятся чтения: что, когда и какой ассистент.").foregroundStyle(.secondary)
            }
            ForEach(model.activity.recent.prefix(8)) { r in
                Row(
                    symbol: r.ok == false ? "exclamationmark.circle" : "clock", color: .secondary,
                    title: Words.done(r), hint: Words.details(r))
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

    @ViewBuilder private var others: some View {
        Picker("Программа", selection: $model.assistant) {
            ForEach(Assistant.allCases) { Text($0.rawValue).tag($0) }
        }
        if model.uv == nil {
            Text("Сначала установите uv: brew install uv").foregroundStyle(.secondary)
        } else {
            LabeledContent {
                Button(model.copied == model.assistant ? "Скопировано" : "Скопировать") {
                    model.copy(model.assistant)
                }
            } label: {
                Text("Настройка подключения")
                Text("Куда вставить: \(model.assistant.place)")
            }
        }
    }
}

/// Пояснение под разделом.
struct Note: View {
    let text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text).font(.footnote).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading)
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
    let showDefault: Bool

    var body: some View {
        HStack(spacing: 10) {
            Avatar(name: Words.accountTitle(account), tint: tint)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(Words.accountTitle(account)).font(.headline).lineLimit(1)
                    if showDefault, account.isDefault == true {
                        Text("по умолчанию")
                            .font(.caption).foregroundStyle(.secondary).fixedSize()
                            .padding(.horizontal, 6).padding(.vertical, 1)
                            .background(.quaternary, in: Capsule())
                            .help(Words.accountDefault)
                    }
                }
                Text(Words.accountHint(account)).font(.callout).foregroundStyle(.secondary).lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 12)
            HStack(spacing: 6) {
                Circle().fill(color).frame(width: 8, height: 8).accessibilityHidden(true)
                Text(Words.accountState(account)).foregroundStyle(.secondary)
            }
            .fixedSize()
        }
        .accessibilityElement(children: .combine)
    }

    private var color: Color { account.authLost != nil ? .red : account.online == false ? .orange : .green }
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
