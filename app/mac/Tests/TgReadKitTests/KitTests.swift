import Foundation
import Testing

@testable import TgReadKit

private func temp() -> URL {
    let url = FileManager.default.temporaryDirectory.appending(path: "tgk-\(UUID().uuidString.prefix(8))")
    try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private func paths(_ dir: URL, state: String?, installed: Bool = true) throws -> Paths {
    let agent = dir.appending(path: "agent.plist")
    if installed { try Data().write(to: agent) }
    try state.map { try Data($0.utf8).write(to: dir.appending(path: "state.json")) }
    return Paths(run: dir, activity: dir, agent: agent, root: dir)
}

private func status(_ json: String) throws -> ServiceStatus {
    try JSONDecoder().decode(ServiceStatus.self, from: Data(json.utf8))
}

@Test func stoppedServiceIsNotAsked() throws {
    // Подключение к сокету подняло бы остановленную службу
    let states: [(String?, Bool, Health)] = [
        (nil, false, .notInstalled), (nil, true, .neverStarted),
        (#"{"running":false,"last_stop":"команда stop"}"#, true, .stopped("команда stop")),
        (#"{"running":true,"pid":5}"#, true, .stopped(nil)),  // процесс умер, не записав остановку
        (#"{"running":false,"gave_up":true}"#, true, .gaveUp),
        (#"{"running":false,"last_stop":"команда stop","logged_out":true}"#, true, .loggedOut),
        (#"{"running":false,"auth_lost_by":{"work":{"error":"X","at":1.5}}}"#, true, .needsLogin(["work"])),
    ]
    for (state, installed, expected) in states {
        var asked = false
        let p = try paths(temp(), state: state, installed: installed)
        let got = Service.probe(p, alive: { _ in false }) { _ in
            asked = true
            return nil
        }
        #expect(got.health == expected)
        #expect(!asked)
    }
}

@Test func runningServiceAnswers() throws {
    let p = try paths(temp(), state: #"{"running":true,"pid":5}"#)
    #expect(Service.probe(p, alive: { _ in true }, ask: { _ in nil }).health == .silent)
    let reply = Data(#"{"id":0,"status":{"started":1,"online":true,"ready_at":2,"pid":5,"stats":{"calls":1}}}"#.utf8)
    #expect(Service.probe(p, alive: { _ in true }, ask: { _ in reply }).health == .ready)
}

@Test func healthFromStatus() throws {
    #expect(Service.health(try status(#"{"started":1,"online":false}"#)) == .connecting)
    #expect(
        Service.health(try status(#"{"started":1,"online":false,"ready_at":1,"offline_since":7}"#))
            == .offline(since: 7))
    let one =
        #"{"started":1,"online":true,"ready_at":1,"accounts":[{"name":"main"},{"name":"work","auth_lost":{"error":"X"}}]}"#
    #expect(Service.health(try status(one)) == .needsLogin(["work"]))
}

@Test func accessMode() throws {
    #expect(try status(#"{"started":1,"access":"write"}"#).access == "write")
    #expect(try status(#"{"started":1}"#).access == nil)
    #expect(AccessMode(service: nil) == .read)
    #expect(AccessMode(service: "admin") == .read)
    #expect(AccessMode.allCases.map { Words.access($0) } == ["Чтение", "Чтение и запись", "Полный доступ"])
    #expect(try !status(#"{"started":1,"access":"read"}"#).canSwitchAccess)  // служба прежней версии
    #expect(try status(#"{"started":1,"telethon":"1.46.0"}"#).canSwitchAccess)
}

@Test func abilities() {
    func allowed(_ mode: AccessMode) -> Int { Words.abilities.count { $0.allowed(in: mode) } }
    #expect(AccessMode.allCases.map(allowed) == [1, 4, 6])
    // каждое действие подтверждает человек
    #expect(Words.abilities.filter { $0.from == .full }.allSatisfy { $0.note != nil })
    #expect(Words.accessState(viewed: .read, current: .read, canSwitch: true) == "Этот режим включён.")
    // без вопроса — только «прочитано»
    #expect(
        Words.abilities.filter { $0.from == .write && $0.note == nil }.map(\.title) == ["Отмечать чаты прочитанными"])
    #expect(Words.accessState(viewed: .full, current: .read, canSwitch: true).contains("«Чтение». Для смены"))
    #expect(Words.accessState(viewed: .full, current: .read, canSwitch: false) == "Сейчас включён режим «Чтение».")
}

@Test func accessScript() {
    for (mode, word) in [(AccessMode.read, "только читать"), (.write, "писать от вашего имени"), (.full, "удалять")] {
        let command =
            "/usr/bin/env -i PATH=/usr/bin:/bin /usr/local/opt/tg-readd/bin/tg-readd access \(mode.rawValue) --confirmed"
        #expect(mode.script.hasPrefix("do shell script \"\(command)\" with prompt \""))
        #expect(mode.script.hasSuffix("\" with administrator privileges"))
        #expect(mode.script.filter { $0 == "\"" }.count == 4)  // кавычка в тексте оборвала бы строку AppleScript
        #expect(!mode.script.contains("\\"))
        #expect(mode.script.contains(word) && mode.script.contains("«\(Words.access(mode))»"))
    }
    #expect(AccessMode.outcome(code: 0, errors: "") == .saved)
    #expect(AccessMode.outcome(code: 1, errors: "0:9: execution error: User canceled. (-128)") == .cancelled)
    #expect(AccessMode.outcome(code: 1, errors: "0:9: execution error: Режим не изменён (1)") == .failed)
    #expect(AccessMode.outcome(code: -1, errors: "") == .failed)
}

@Test func accountsWithSameName() throws {
    let json = #"""
        {"started":1,"accounts":[{"name":"main","account":"Анна","username":"anna","default":true,"online":true},
        {"name":"work","account":"Анна","username":"","online":false},{"name":"x","auth_lost":{"error":"X"}}]}
        """#
    let a = try #require(try status(json).accounts)
    #expect(a.map(Words.accountTitle) == ["Анна", "Анна", "x"])
    #expect(a.map(Words.accountHint) == ["@anna · main", "work", "x"])
    #expect(a.map(Words.accountState) == ["подключён", "нет связи", "нужен вход"])
    #expect(a.map(\.isDefault) == [true, nil, nil])
}

@Test func mainAccount() throws {
    let dir = temp()
    let paths = try paths(dir, state: nil)
    let two = try status(#"{"started":1,"accounts":[{"name":"main","default":true},{"name":"work"}]}"#)
    func now(_ s: ServiceStatus) -> Snapshot { Snapshot(health: .ready, status: s, chosen: MainAccount.load(paths)) }
    func shown() -> String? { now(two).mainAccount }
    func buttons(_ s: ServiceStatus) -> [String] { (s.accounts ?? []).filter(now(s).canBeMain).map(\.name) }
    let one = try status(#"{"started":1,"accounts":[{"name":"main","default":true}]}"#)
    #expect(buttons(two) == ["work"] && buttons(one).isEmpty && !now(two).mainLost)
    #expect(shown() == "main")
    try MainAccount.save("work", paths)
    #expect(shown() == "work")
    #expect(try String(contentsOf: dir.appending(path: "main-account"), encoding: .utf8) == "work\n")
    let file = try FileManager.default.attributesOfItem(atPath: dir.appending(path: "main-account").path)
    #expect(file[.posixPermissions] as? Int == 0o600)
    #expect(buttons(two) == ["main"])
    for lost in ["gone", ""] {  // из выбранного аккаунта вышли; файл испорчен
        try MainAccount.save(lost, paths)
        #expect(shown() == nil && now(two).mainLost)
        #expect(buttons(two) == ["main", "work"] && buttons(one) == ["main"])
    }
}

@Test func tints() {
    let names = ["main", "om", "work", "a", "b", "c", "d", "e"]
    let all = Tint.numbers(names, of: 8)
    #expect(Set(all.values).count == 8)
    #expect(Tint.numbers(names, of: 8) == all)
    #expect(Tint.numbers(names + ["лишний"], of: 8).count == 9)  // аккаунтов больше, чем цветов
}

@Test func modelList() throws {
    let json = #"""
        {"models":[{"id":"claude","state":"missing","note":""},{"id":"codex","state":"connected","note":""},
        {"id":"kimi","state":"conflict","note":"Занято."}]}
        """#
    let list = try #require(Model.list(Data(json.utf8)))
    #expect(list.map(\.id) == [.codex, .kimi, .claude])
    #expect(
        Words.modelHint(list[0], justConnected: true)
            == "Приложение ChatGPT и Codex. Перезапустите ChatGPT, а в терминале откройте новый сеанс.")
    #expect(Words.modelHint(list[0], justConnected: false) == "Приложение ChatGPT и Codex")
    let desktop =
        #"{"models":[{"id":"desktop","state":"missing","note":""},{"id":"codex","state":"missing","note":""}]}"#
    #expect(Model.list(Data(desktop.utf8))?.map(\.id) == [.codex])
    #expect(Words.modelHint(list[1], justConnected: false) == "Kimi Code. Занято.")
    #expect(Model.list(Data("сбой".utf8)) == nil)
}

@Test func geminiPrograms() throws {
    func rows(_ antigravity: String, _ gemini: String) throws -> [String] {
        let json =
            #"{"models":[{"id":"antigravity","state":"\#(antigravity)","note":""},{"id":"gemini","state":"\#(gemini)","note":""}]}"#
        let list = try #require(Model.list(Data(json.utf8)))
        #expect(list.allSatisfy { Words.model($0.id).title == "Gemini" })
        return list.map { Words.modelHint($0, justConnected: false) }
    }
    #expect(try rows("available", "connected") == ["Antigravity CLI", "Gemini CLI"])
    #expect(try rows("available", "missing") == ["Antigravity CLI"])
    #expect(try rows("missing", "available") == ["Gemini CLI"])
    #expect(try rows("missing", "missing") == ["Antigravity CLI или Gemini CLI"])
}

@Test func realSocket() async throws {
    let path = "/tmp/tgk-\(UUID().uuidString.prefix(8)).sock"
    let server = Process()
    server.executableURL = URL(filePath: "/usr/bin/nc")
    server.arguments = ["-lU", path]
    let (input, output) = (Pipe(), Pipe())
    (server.standardInput, server.standardOutput) = (input, output)
    try server.run()
    defer {
        server.terminate()
        unlink(path)
    }
    for _ in 0..<100 where !FileManager.default.fileExists(atPath: path) {
        try await Task.sleep(for: .milliseconds(50))
    }
    input.fileHandleForWriting.write(Data("{\"status\":{\"started\":1}}\n".utf8))
    let reply = Service.askStatus(socket: path, timeout: 10)
    #expect(reply == Data("{\"status\":{\"started\":1}}\n".utf8))
    #expect(output.fileHandleForReading.availableData == Data("{\"op\":\"status\",\"id\":0}\n".utf8))
    #expect(Service.askStatus(socket: "/tmp/нет-такого.sock") == nil)
}

@Test func activityFolder() throws {
    let dir = temp()
    let item = { (pid: Int, end: String) in
        #"{"pid":\#(pid),"cmd":"history","chat":"Дача","by":"Codex","started":\#(pid)\#(end)}"#
    }
    try Data(item(7, "").utf8).write(to: dir.appending(path: "7.json"))
    try Data(item(8, "").utf8).write(to: dir.appending(path: "8.json"))  // этот процесс уже мёртв
    try Data("{".utf8).write(to: dir.appending(path: "9.json"))
    // Записались не по порядку; одна испорчена, у другой время из будущего
    let list = [
        item(3, #","ended":4,"ok":false"#), item(1, #","ended":2,"ok":true"#), #"{"cmd":"history"}"#,
        item(5, #","ended":900000"#),
    ]
    let recent = "{\"recent\":[\(list.joined(separator: ","))]}"
    try Data(recent.utf8).write(to: dir.appending(path: "recent.json"))
    let a = Activity.load(dir, now: Date(timeIntervalSince1970: 100)) { $0 == 7 }
    #expect(a.now.map(\.pid) == [7])
    #expect(a.recent.map(\.pid) == [3, 1])
    #expect(Activity.load(dir, now: Date(timeIntervalSince1970: 7 * 86400 + 3)).recent.map(\.pid) == [3])
    #expect(Activity.load(dir.appending(path: "нет")) == Activity())
}

@Test func words() {
    let now = Date(timeIntervalSince1970: 10_000)
    let r = Reading(pid: 1, cmd: "history", chat: "Дача", by: "Codex", started: 9_000, ended: 9_400, ok: false)
    #expect(Words.doing(r) == "Читает: «Дача»")
    #expect(Words.details(r, now: now) == "Codex · 10 мин назад · не удалось")
    #expect(Words.done(Reading(pid: 1, cmd: "новая", started: 1)) == "Чтение")
    #expect(Words.summary(.ready, [r]) == "Читает: «Дача»")
    #expect(Words.summary(.offline(since: nil), [r]) == "Нет связи с Telegram")
}

@Test func readingDetails() throws {
    let id = "0b1c2d3e-1111-2222-3333-444455556666"
    let new = { (by: String, folder: String, session: String) in
        Reading(
            pid: 1, cmd: "history", by: by, why: "Сверяю время", account: "work", folder: folder, session: session,
            started: 0, ended: 75, ok: true)
    }
    #expect(new("Claude Code", "/Users/a/it's", id).resume == "cd '/Users/a/it'\\''s' && claude -r \(id)")
    let accent = new("Claude Code", "/a'\u{301}; x", id).resume ?? ""
    #expect(Array(accent.utf8) == Array("cd '/a'\\''\u{301}; x' && claude -r \(id)".utf8))
    #expect(new("Codex", "", id).resume == "codex resume \(id)")
    #expect(new("Claude Code", "", id).resume == nil)
    #expect(new("Claude Code", "/a", "$(id); x").resume == nil)
    #expect(new("Claude Code", "/a\nrm", id).resume == nil)
    #expect(new("Cursor", "/a", id).resume == nil)
    let r = new("Codex", "/Users/a/p", id)
    #expect(Words.hint(r, now: Date(timeIntervalSince1970: 200)) == "Сверяю время\nCodex · 2 мин назад")
    let hint = { (by: String, why: String?) in
        Words.hint(
            Reading(pid: 1, cmd: "history", by: by, why: why, started: 0, ended: 75),
            now: Date(timeIntervalSince1970: 200))
    }
    #expect(hint("Codex", "") == "Цель не указана\nCodex · 2 мин назад")
    #expect(hint("", "") == "запуск из терминала · 2 мин назад")
    #expect(hint("", nil) == "2 мин назад")
    let facts = Words.facts(r, accounts: [], home: "/Users/a", zone: .gmt).map { "\($0): \($1)" }
    #expect(facts == ["Аккаунт: work", "Начато: 1 января, 00:00:00", "Длилось: 1 мин 15 с", "Папка: ~/p"])
}

@Test func oldAndRepeated() throws {
    let old = #"{"pid":1,"cmd":"history","chat":"","by":"","started":1,"ended":2,"ok":true}"#
    let r = try JSONDecoder().decode(Reading.self, from: Data(old.utf8))
    #expect(Words.details(r, now: Date(timeIntervalSince1970: 3)) == "только что")
    let one = { (cmd: String, ok: Bool) in Reading(pid: 1, cmd: cmd, started: 1, ended: 2, ok: ok) }
    let list = Activity.folded([
        one("history", true), one("status", true), one("history", true), one("accounts", false), one("history", true),
    ])
    #expect(list.map(\.cmd) == ["history", "accounts", "history"])
    #expect(list.map(\.times) == [2, 1, 1])
    let late = Reading(pid: 9, cmd: "history", started: 8, ended: 9, ok: true)
    let early = one("history", true)
    #expect(Activity.folded([late, early]).map(\.id) == [early.id])
    let words = Words.details(list[0], now: Date(timeIntervalSince1970: 3))
    #expect(words == "запуск из терминала · подряд: 2 · только что")
}

@Test func historyByDay() {
    var utc = Calendar(identifier: .gregorian)
    utc.timeZone = .gmt
    let day = 86400.0
    let new = { (t: Double) in Reading(pid: 1, cmd: "history", by: "Codex", started: t, ended: t, ok: true) }
    // Одинаковые, но в разные дни: полночь их разделяет
    let list = Activity.folded([new(3 * day + 60), new(3 * day), new(3 * day - 60), new(day + 3600)], utc)
    #expect(list.map(\.times) == [2, 1, 1])
    let now = Date(timeIntervalSince1970: 3 * day + 180)
    let days = Activity(recent: list).byDay(utc)
    #expect(days.map { Words.day($0.id, now: now, utc) } == ["Сегодня", "Вчера", "2 января"])
    #expect(days.map(\.readings.count) == [1, 1, 1])
    #expect(Activity(recent: list).byDay(utc, first: 2).count == 2)
    #expect(
        list.map { Words.details($0, now: now, utc) } == [
            "Codex · подряд: 2 · 2 мин назад", "Codex · 23:59", "Codex · 01:00",
        ])
    #expect(Activity(recent: [new(1e300), new(-1e300)]).byDay(utc).count == 2)
}

@Test func strangeTime() {
    #expect(Words.age(-1e300).hasSuffix(" дн"))
    #expect(Words.age(1e300) == "меньше минуты")
}

@Test func updateNotice() throws {
    let dir = temp()
    let p = Paths(run: dir, activity: dir.appending(path: "activity"), agent: dir, root: dir)
    try FileManager.default.createDirectory(at: dir.appending(path: "lib"), withIntermediateDirectories: true)
    try Data(#"{"commit":"a"}"#.utf8).write(to: dir.appending(path: "lib/build-info.json"))
    #expect(!Service.updateReady(p))
    for (check, expected) in [
        (#"{"notified":"","installed":"a","ready":"b"}"#, true),
        (#"{"notified":"b","installed":"a","ready":""}"#, false),
        (#"{"notified":"b","installed":"0","ready":"a"}"#, false),  // с тех пор обновили
        (#"{"notified":"b"}"#, false),
    ] {
        try Data(check.utf8).write(to: dir.appending(path: "update-check.json"))
        #expect(Service.updateReady(p) == expected)
    }
}
