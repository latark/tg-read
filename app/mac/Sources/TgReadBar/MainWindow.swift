import SwiftUI
import TgReadKit

struct MainWindow: View {
    @Bindable var model: AppModel

    var body: some View {
        Form {
            state
            if !model.activity.now.isEmpty { now }
            recent
            connect
            Section {
                Toggle(
                    "Открывать при входе в систему",
                    isOn: Binding(get: { model.launchAtLogin }, set: { model.setLaunchAtLogin($0) }))
            }
        }
        .formStyle(.grouped)
        .frame(minWidth: 480, minHeight: 420)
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
                ) { Link("Как обновить", destination: URL(string: "https://github.com/latark/tg-read#readme")!) }
            }
            if let notice = model.notice {
                Text(notice).foregroundStyle(.secondary)
            }
            ForEach(model.snapshot.status?.accounts ?? []) { a in
                LabeledContent {
                    Text(a.authLost != nil ? "нужен вход" : a.online == false ? "нет связи" : "подключён")
                } label: {
                    Text(a.account.flatMap { $0.isEmpty ? nil : $0 } ?? a.name)
                }
            }
            if let status = model.snapshot.status {
                let access = Words.access(status.access)
                Row(symbol: "hand.raised", color: .secondary, title: access.title, hint: access.hint) {
                    Button("Изменить…") { model.terminal(.access) }
                }
            }
        }
    }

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
            Link("Как установить", destination: URL(string: "https://github.com/latark/tg-read#readme")!)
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

    private var connect: some View {
        Section {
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
        } header: {
            Text("Подключить ассистента")
        } footer: {
            Text("Прочитанные сообщения попадут в этого ассистента и в его модель.")
                .font(.footnote).foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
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
