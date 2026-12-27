// Navin's Mission Control - Outlook host helper (step 1: structure-only probe).
//
// This is the ONLY program that should be given Full Disk Access. It opens Outlook for Mac's
// local database READ-ONLY (SQLITE_OPEN_READONLY) and, in probe mode, prints structure only:
// database files and sizes, table names, column names and row counts. No mail, subject, address
// or calendar content is printed. It makes no network connections.
//
// Build:  ./helper/build.sh        Run:  ~/.config/repo-hub/bin/mission-outlook-helper probe
import Foundation
import SQLite3

let profilesDir = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Group Containers/UBF8T346G9.Office/Outlook/Outlook 15 Profiles")
let interesting = ["mail", "message", "calendar", "event", "folder", "account", "category", "task"]

func fileSize(_ url: URL) -> Int64? {
    (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber)?.int64Value
}

func mb(_ n: Int64?) -> String { n.map { String(format: "%.1f MB", Double($0) / 1e6) } ?? "none" }

func query(_ db: OpaquePointer, _ sql: String) -> [[String]] {
    var stmt: OpaquePointer?
    guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [] }
    defer { sqlite3_finalize(stmt) }
    var rows: [[String]] = []
    while sqlite3_step(stmt) == SQLITE_ROW {
        var r: [String] = []
        for i in 0..<sqlite3_column_count(stmt) {
            r.append(sqlite3_column_text(stmt, i).map { String(cString: $0) } ?? "")
        }
        rows.append(r)
    }
    return rows
}

func quoteIdent(_ s: String) -> String { "\"" + s.replacingOccurrences(of: "\"", with: "\"\"") + "\"" }

func probe() -> Int32 {
    let fm = FileManager.default
    let profiles: [String]
    do {
        profiles = try fm.contentsOfDirectory(atPath: profilesDir.path)
    } catch let e as NSError {
        let under = (e.userInfo[NSUnderlyingErrorKey] as? NSError).map { " (\($0.domain) \($0.code))" } ?? ""
        print("Cannot read \(profilesDir.path): \(e.domain) \(e.code)\(under)")
        if e.code == NSFileReadNoSuchFileError {
            print("The folder does not exist: Outlook may keep its data elsewhere (New Outlook?).")
        } else {
            print("Permission denied. macOS checks the app that STARTED this program: run it via ./helper/run-probe.sh")
            print("(launchd), and give Full Disk Access to: \(CommandLine.arguments[0])")
        }
        return 2
    }
    print("profiles: \(profiles.sorted())")
    for p in profiles.sorted() {
        let dataDir = profilesDir.appendingPathComponent(p).appendingPathComponent("Data")
        guard let files = try? fm.contentsOfDirectory(atPath: dataDir.path) else { continue }
        for f in files.sorted() where f.hasSuffix(".sqlite") {
            let url = dataDir.appendingPathComponent(f)
            print("\n=== \(p)/Data/\(f)  main \(mb(fileSize(url))), wal \(mb(fileSize(URL(fileURLWithPath: url.path + "-wal"))))")
            var db: OpaquePointer?
            let rc = sqlite3_open_v2(url.path, &db, SQLITE_OPEN_READONLY, nil)
            guard rc == SQLITE_OK, let db else {
                print("read-only open failed: \(String(cString: sqlite3_errstr(rc)))")
                continue
            }
            defer { sqlite3_close(db) }
            sqlite3_busy_timeout(db, 3000)
            let mode = query(db, "pragma journal_mode").first?.first ?? "?"
            let tables = query(db, "select name from sqlite_master where type='table' order by name").map { $0[0] }
            print("journal_mode \(mode), tables \(tables.count)")
            for t in tables {
                if tables.count > 40 && !interesting.contains(where: { t.lowercased().contains($0) }) { continue }
                let cols = query(db, "pragma table_info(\(quoteIdent(t)))").map { $0[1] }
                let n = query(db, "select count(*) from \(quoteIdent(t))").first?.first ?? "?"
                print("- \(t) (\(n) rows): \(cols.joined(separator: ", "))")
            }
        }
        // Value shapes for the tables we will read: types per column, and min/max for numeric
        // date/time columns (numbers only, so the epoch/format can be confirmed). No text values.
        for f in files.sorted() where f == "Outlook.sqlite" {
            var db: OpaquePointer?
            guard sqlite3_open_v2(dataDir.appendingPathComponent(f).path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK,
                  let db else { continue }
            defer { sqlite3_close(db) }
            for t in ["Mail", "CalendarEvents", "Folders"] {
                let cols = query(db, "pragma table_info(\(quoteIdent(t)))").map { $0[1] }
                guard !cols.isEmpty else { continue }
                print("\n--- value shapes: \(t)")
                for c in cols {
                    let q = quoteIdent(c)
                    let types = query(db, "select typeof(\(q)), count(*) from \(quoteIdent(t)) group by 1")
                        .map { "\($0[0])=\($0[1])" }.joined(separator: " ")
                    var extra = ""
                    let lc = c.lowercased()
                    if lc.contains("time") || lc.contains("date") {
                        if let r = query(db, "select min(\(q)), max(\(q)) from \(quoteIdent(t)) where typeof(\(q)) in ('integer','real')").first {
                            extra = "  min=\(r[0]) max=\(r[1])"
                        }
                    } else if lc.contains("type") || lc.contains("flag") || lc.contains("status") || lc.contains("class") {
                        let vals = query(db, "select \(q), count(*) from \(quoteIdent(t)) where typeof(\(q))='integer' group by 1 order by 2 desc limit 8")
                            .map { "\($0[0]):\($0[1])" }.joined(separator: ",")
                        if !vals.isEmpty { extra = "  values=\(vals)" }
                    } else if types.contains("text") {
                        if let r = query(db, "select avg(length(\(q))), max(length(\(q))) from \(quoteIdent(t)) where typeof(\(q))='text'").first {
                            extra = "  text_len avg=\(r[0].prefix(6)) max=\(r[1])"
                        }
                    }
                    print("  \(c): \(types)\(extra)")
                }
            }
        }
        // Data sub-folders: names, file counts, extensions (folder names are Outlook's own, e.g. "Messages").
        if let subs = try? fm.contentsOfDirectory(atPath: dataDir.path) {
            for sub in subs.sorted() {
                var isDir: ObjCBool = false
                let d = dataDir.appendingPathComponent(sub)
                guard fm.fileExists(atPath: d.path, isDirectory: &isDir), isDir.boolValue else { continue }
                var n = 0
                var exts: [String: Int] = [:]
                if let e = fm.enumerator(atPath: d.path) {
                    while let x = e.nextObject() as? String {
                        n += 1
                        let ext = (x as NSString).pathExtension.lowercased()
                        if !ext.isEmpty { exts[ext, default: 0] += 1 }
                    }
                }
                let top = exts.sorted { $0.value > $1.value }.prefix(5).map { "\($0.key)=\($0.value)" }.joined(separator: " ")
                print("\nData/\(sub): \(n) entries  \(top)")
            }
        }
        for name in ["Message Sources", "Event Sources"] {
            let d = dataDir.appendingPathComponent(name)
            if let e = fm.enumerator(atPath: d.path) {
                var n = 0
                while e.nextObject() != nil { n += 1 }
                print("\nfolder \(p)/Data/\(name): \(n) entries")
            }
        }
    }
    return 0
}

// "locate": find where (New) Outlook keeps its local data. Prints folder paths, sizes, file counts
// and the names/sizes of database-like files only. Reads no file contents.
func locate() -> Int32 {
    let home = FileManager.default.homeDirectoryForCurrentUser
    let roots: [(String, Int)] = [
        ("Library/Group Containers/UBF8T346G9.Office", 5),
        ("Library/Containers/com.microsoft.Outlook/Data", 7),
    ]
    let dbExt: Set<String> = ["sqlite", "db", "sqlite3", "hxd", "hxs", "edb", "ldb", "log", "realm", "olk15message", "olk15msgsource"]
    for (rel, maxDepth) in roots {
        let root = home.appendingPathComponent(rel)
        print("\n##### \(rel)")
        do {
            _ = try FileManager.default.contentsOfDirectory(atPath: root.path)
        } catch let err as NSError {
            let under = (err.userInfo[NSUnderlyingErrorKey] as? NSError).map { " (\($0.domain) \($0.code))" } ?? ""
            print("cannot read: \(err.domain) \(err.code)\(under)  -> Full Disk Access missing for this build?")
            continue
        }
        var errors = 0
        guard let e = FileManager.default.enumerator(at: root, includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey],
                                                     options: [.skipsPackageDescendants], errorHandler: { url, err in
            errors += 1
            if errors <= 5 { print("  skipped (\((err as NSError).code)): \(url.path.dropFirst(root.path.count + 1))") }
            return true
        }) else {
            print("cannot enumerate"); continue
        }
        var dirStats: [String: (Int64, Int)] = [:]
        var dbFiles: [String: Int64] = [:]
        let base = root.path.count + 1
        for case let u as URL in e {
            let relPath = String(u.path.dropFirst(base))
            let depth = relPath.split(separator: "/").count
            let vals = try? u.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey])
            if vals?.isDirectory == true {
                if depth >= maxDepth { e.skipDescendants() }
                continue
            }
            let size = Int64(vals?.fileSize ?? 0)
            let parts = relPath.split(separator: "/").map(String.init)
            let key = parts.dropLast().prefix(maxDepth).joined(separator: "/")
            let cur = dirStats[key] ?? (0, 0)
            dirStats[key] = (cur.0 + size, cur.1 + 1)
            let ext = (parts.last ?? "").split(separator: ".").last.map { String($0).lowercased() } ?? ""
            if dbExt.contains(ext) && size > 100_000 { dbFiles[relPath] = size }
        }
        for (k, v) in dirStats.sorted(by: { $0.value.0 > $1.value.0 }).prefix(40) where v.0 > 1_000_000 {
            print(String(format: "%9.1f MB %7d files  %@", Double(v.0) / 1e6, v.1, k))
        }
        if errors > 5 { print("  ... \(errors) folders skipped in total") }
        print("-- database-like files > 100 KB:")
        for (k, v) in dbFiles.sorted(by: { $0.value > $1.value }).prefix(40) {
            print(String(format: "%9.1f MB  %@", Double(v) / 1e6, k))
        }
    }
    return 0
}

// MARK: - serve: read-only summaries for ONE paired client (Mission Control) over 127.0.0.1
//
// * Listens on 127.0.0.1 only. Docker Desktop forwards host.docker.internal to it.
// * Every client must pair first: the helper shows a macOS dialog with a 6-digit code that the
//   dashboard also shows; nothing is served until you click Allow. Only the SHA-256 of the
//   client's secret is kept, in memory only. A new pairing replaces the old one.
// * Fixed queries only: recent received mail headers + short preview, and calendar events for a
//   few days. No arbitrary SQL, no file access, no write. No outbound network connections.
import Network
import CryptoKit
import Security

// MARK: - Keychain vault for Mission Control's own tokens (Jira, Gitea)
// Items are created by this signed helper, so only this helper can read them without a prompt.
// Only a PAIRED client can store or fetch them, and only these fixed names exist.
let vaultService = "repo-hub-helper"
let vaultNames: Set<String> = ["jira", "gitea", "teams"]

func vaultSet(_ name: String, _ value: String) -> Bool {
    let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                            kSecAttrService as String: vaultService, kSecAttrAccount as String: name]
    SecItemDelete(q as CFDictionary)
    var add = q
    add[kSecValueData as String] = Data(value.utf8)
    add[kSecAttrLabel as String] = "Mission Control \(name) token"
    return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
}

func vaultGet(_ name: String) -> String? {
    let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: vaultService,
                            kSecAttrAccount as String: name, kSecReturnData as String: true,
                            kSecMatchLimit as String: kSecMatchLimitOne]
    var out: CFTypeRef?
    guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data else { return nil }
    return String(data: d, encoding: .utf8)
}

func vaultDelete(_ name: String) {
    let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                            kSecAttrService as String: vaultService, kSecAttrAccount as String: name]
    SecItemDelete(q as CFDictionary)
}

let helperPort: UInt16 = 47615
let maxPreview = 240

func hex(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }
func sha256(_ s: String) -> Data { Data(SHA256.hash(data: Data(s.utf8))) }
func pairCode(_ secret: String) -> String {
    // 6 digits derived from the secret; the dashboard computes the same code.
    let d = sha256("pair:" + secret)
    let n = d.prefix(4).reduce(UInt32(0)) { ($0 << 8) | UInt32($1) } % 1_000_000
    return String(format: "%06u", n)
}
func constantTimeEqual(_ a: Data, _ b: Data) -> Bool {
    guard a.count == b.count else { return false }
    var r: UInt8 = 0
    for i in 0..<a.count { r |= a[a.startIndex + i] ^ b[b.startIndex + i] }
    return r == 0
}
func log(_ s: String) { FileHandle.standardError.write(Data("[\(Date())] \(s)\n".utf8)) }  // never logs content

final class Helper {
    let queue = DispatchQueue(label: "helper")
    var pairedHash: Data?
    var dialogOpen = false
    var pairAttempts: [Date] = []
    var calCache: (Date, [[String: Any]])?

    func outlookDB() -> String? {
        guard let profiles = try? FileManager.default.contentsOfDirectory(atPath: profilesDir.path) else { return nil }
        for p in profiles.sorted() {
            let db = profilesDir.appendingPathComponent(p).appendingPathComponent("Data/Outlook.sqlite").path
            if FileManager.default.fileExists(atPath: db) { return db }
        }
        return nil
    }

    // ---------------------------------------------------------------- mail (SQLite, read-only)
    func mail(days: Int, limit: Int) -> [String: Any] {
        guard let path = outlookDB() else { return ["error": "Outlook database not found or not readable"] }
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK, let db else {
            return ["error": "cannot open Outlook database read-only"]
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 3000)
        let sql = """
        select m.Message_TimeReceived, m.Message_SenderList, m.Message_SenderAddressList,
               m.Message_NormalizedSubject, m.Message_Preview, m.Message_ReadFlag, m.Record_Priority,
               m.Message_InferenceClassification, m.Record_ExchangeOrEasId, f.Folder_Name,
               m.Message_ToRecipientAddressList, m.Message_HasAttachment, m.Conversation_ConversationID
        from Mail m left join Folders f on f.Record_RecordID = m.Record_FolderID
        where m.Message_TimeReceived >= ? and m.Message_IsOutgoingMessage = 0 and m.Message_MarkedForDelete = 0
        order by m.Message_TimeReceived desc limit ?
        """
        var st: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &st, nil) == SQLITE_OK else {
            return ["error": "query failed: " + String(cString: sqlite3_errmsg(db))]
        }
        defer { sqlite3_finalize(st) }
        sqlite3_bind_int64(st, 1, Int64(Date().timeIntervalSince1970) - Int64(days) * 86400)
        sqlite3_bind_int(st, 2, Int32(limit))
        func text(_ i: Int32) -> String { sqlite3_column_text(st, i).map { String(cString: $0) } ?? "" }
        var out: [[String: Any]] = []
        while sqlite3_step(st) == SQLITE_ROW {
            out.append([
                "received": sqlite3_column_int64(st, 0),
                "from_name": String(text(1).prefix(200)),
                "from": String(text(2).prefix(200)),
                "subject": String(text(3).prefix(300)),
                "preview": String(text(4).prefix(maxPreview)),
                "is_read": sqlite3_column_int(st, 5) != 0,
                "priority": sqlite3_column_int(st, 6),
                "other_inbox": sqlite3_column_int(st, 7) == 1,
                "ews_id": text(8),
                "folder": String(text(9).prefix(80)),
                "to": String(text(10).prefix(400)),
                "has_attachment": sqlite3_column_int(st, 11) != 0,
                "conversation": sqlite3_column_int64(st, 12),
            ])
        }
        log("mail: \(out.count) rows for \(days) days")
        return ["mail": out]
    }

    // ---------------------------------------------------------------- calendar (Outlook scripting)
    // The SQLite table has times but no titles, so events come from Outlook's own scripting
    // interface, using read-only "get" access only. Outlook returns a recurring series as ONE
    // master event (with its first start time), so the helper expands each series' recurrence
    // rule locally into the occurrences that fall in the window. Edited occurrences (exceptions)
    // come back as their own events and replace the generated one. Outlook's "get occurrence of"
    // command is NOT used, because it can create an exception object (a write).
    // Needs Outlook running + one-time Automation consent.

    struct Master {
        let id: Int; let subject: String; let start: Date; let end: Date; let location: String; let allDay: Bool
        let type: String; let interval: Int; let seriesStart: Date?; let endType: String; let endDate: Date?
        let endCount: Int; let days: Set<Int>; let dayOfMonth: Int; let month: Int; let ordinal: Int
    }

    static func fourCC(_ s: String) -> FourCharCode { s.utf8.reduce(0) { ($0 << 8) | FourCharCode($1) } }
    static func code(_ v: FourCharCode) -> String {
        String(bytes: [UInt8(v >> 24 & 0xff), UInt8(v >> 16 & 0xff), UInt8(v >> 8 & 0xff), UInt8(v & 0xff)], encoding: .ascii) ?? ""
    }

    func parseMaster(_ e: NSAppleEventDescriptor) -> Master? {
        guard e.numberOfItems >= 7, let start = e.atIndex(3)?.dateValue, let end = e.atIndex(4)?.dateValue,
              let rec = e.atIndex(7), rec.descriptorType != Helper.fourCC("msng") else { return nil }
        func k(_ c: String) -> NSAppleEventDescriptor? { rec.forKeyword(Helper.fourCC(c)) }
        let typ = k("ReTy").map { Helper.code($0.enumCodeValue) } ?? ""
        var days = Set<Int>()  // 1 = Sunday ... 7 = Saturday (Calendar weekday numbering)
        if let dw = k("ReDw") {
            let names = ["rDSu", "rDMo", "rDTu", "rDWe", "rDTh", "rDFr", "rDSa"]
            for (i, n) in names.enumerated() where dw.forKeyword(Helper.fourCC(n))?.booleanValue == true { days.insert(i + 1) }
            if dw.forKeyword(Helper.fourCC("rDDa"))?.booleanValue == true { days = Set(1...7) }
            if dw.forKeyword(Helper.fourCC("rDWD"))?.booleanValue == true { days.formUnion(2...6) }
            if dw.forKeyword(Helper.fourCC("rDWE"))?.booleanValue == true { days.formUnion([1, 7]) }
        }
        var endType = "eNEt", endDate: Date? = nil, endCount = 0
        if let ed = k("ReED") {
            endType = ed.forKeyword(Helper.fourCC("pEnT")).map { Helper.code($0.enumCodeValue) } ?? "eNEt"
            if let d = ed.forKeyword(Helper.fourCC("peDa")) {
                if endType == "eEDt" { endDate = d.dateValue }
                if endType == "eENt" { endCount = Int(d.int32Value) }
            }
        }
        return Master(id: Int(e.atIndex(1)?.int32Value ?? 0), subject: e.atIndex(2)?.stringValue ?? "", start: start, end: end,
                      location: e.atIndex(5)?.stringValue ?? "", allDay: e.atIndex(6)?.booleanValue ?? false,
                      type: typ, interval: max(1, Int(k("ReOi")?.int32Value ?? 1)), seriesStart: k("tStr")?.dateValue,
                      endType: endType, endDate: endDate, endCount: endCount, days: days,
                      dayOfMonth: Int(k("ReDM")?.int32Value ?? 0), month: Int(k("ReMN")?.int32Value ?? 0),
                      ordinal: Int(k("ReOr")?.int32Value ?? 0))
    }

    /// Occurrence start times of one series inside [from, to). Local calendar, like Outlook.
    func occurrences(_ m: Master, from: Date, to: Date) -> [Date] {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = .current
        cal.firstWeekday = 1
        let tod = cal.dateComponents([.hour, .minute, .second], from: m.start)
        let first = cal.date(bySettingHour: tod.hour ?? 0, minute: tod.minute ?? 0, second: tod.second ?? 0,
                             of: m.seriesStart ?? m.start) ?? m.start
        let duration = m.end.timeIntervalSince(m.start)
        let lastDay = m.endType == "eEDt" ? m.endDate.flatMap { cal.date(byAdding: .day, value: 1, to: cal.startOfDay(for: $0)) } : nil
        let hardEnd = min(to, lastDay ?? to)
        var out: [Date] = []
        var count = 0
        // returns false to stop
        func emit(_ d: Date) -> Bool {
            if d < first { return true }
            if d >= hardEnd { return false }
            count += 1
            if m.endType == "eENt" && m.endCount > 0 && count > m.endCount { return false }
            if d.addingTimeInterval(max(duration, 60)) > from { out.append(d) }
            return true
        }
        func at(_ day: Date) -> Date {
            cal.date(bySettingHour: tod.hour ?? 0, minute: tod.minute ?? 0, second: tod.second ?? 0, of: day) ?? day
        }
        func nth(_ year: Int, _ month: Int) -> Date? {  // relative: ordinal-th matching weekday (5 = last)
            guard let mStart = cal.date(from: DateComponents(year: year, month: month, day: 1)),
                  let range = cal.range(of: .day, in: .month, for: mStart) else { return nil }
            let matches = range.compactMap { d -> Date? in
                guard let day = cal.date(from: DateComponents(year: year, month: month, day: d)) else { return nil }
                return m.days.contains(cal.component(.weekday, from: day)) ? day : nil
            }
            guard !matches.isEmpty else { return nil }
            return m.ordinal >= 5 || m.ordinal > matches.count ? matches.last : matches[max(m.ordinal, 1) - 1]
        }
        var guardN = 0
        switch m.type {
        case "eRdp":  // daily
            var d = first
            while guardN < 40000, emit(d) { guardN += 1; d = cal.date(byAdding: .day, value: m.interval, to: d) ?? hardEnd }
        case "eRwp":  // weekly
            let days = m.days.isEmpty ? [cal.component(.weekday, from: first)] : m.days.sorted()
            var week = cal.dateInterval(of: .weekOfYear, for: first)?.start ?? first
            outer: while guardN < 10000 {
                guardN += 1
                for wd in days {
                    if let day = cal.date(byAdding: .day, value: wd - 1, to: week), !emit(at(day)) { break outer }
                }
                week = cal.date(byAdding: .weekOfYear, value: m.interval, to: week) ?? hardEnd
                if week >= hardEnd { break }
            }
        case "eRam", "eRrm", "eRay", "eRry":  // monthly / yearly
            let yearly = m.type == "eRay" || m.type == "eRry"
            let step = yearly ? 12 * m.interval : m.interval
            var c = cal.dateComponents([.year, .month], from: first)
            if yearly, m.month > 0 { c.month = m.month }
            while guardN < 2000 {
                guardN += 1
                guard let y = c.year, let mo = c.month else { break }
                var day: Date? = nil
                if m.type == "eRam" || m.type == "eRay" {
                    if let mStart = cal.date(from: DateComponents(year: y, month: mo, day: 1)),
                       let r = cal.range(of: .day, in: .month, for: mStart) {
                        let dom = m.dayOfMonth > 0 ? min(m.dayOfMonth, r.count) : cal.component(.day, from: first)
                        day = cal.date(from: DateComponents(year: y, month: mo, day: dom))
                    }
                } else {
                    day = nth(y, mo)
                }
                if let day, !emit(at(day)) { break }
                if let next = cal.date(byAdding: .month, value: step, to: cal.date(from: DateComponents(year: y, month: mo, day: 1))!) {
                    if next >= hardEnd { break }
                    c = cal.dateComponents([.year, .month], from: next)
                } else { break }
            }
        default:
            break
        }
        return out
    }

    static func teamsLink(_ content: String) -> String {
        guard let r = content.range(of: #"https://teams\.microsoft\.com/l/meetup-join/[^\s"'<>]+"#, options: .regularExpression) else { return "" }
        return String(content[r])
    }

    func runScript(_ src: String) -> (NSAppleEventDescriptor?, String?) {
        var err: NSDictionary?
        let res = NSAppleScript(source: src)?.executeAndReturnError(&err)
        if let err {
            let n = (err[NSAppleScript.errorNumber] as? Int) ?? 0
            return (nil, n == -1743 ? "Automation permission for Outlook not granted (System Settings > Privacy & Security > Automation)"
                                     : "Outlook scripting error \(n)")
        }
        if res?.stringValue == "NOT_RUNNING" { return (nil, "Outlook is not running") }
        return (res, nil)
    }

    // Non-blocking: replies at once with the last result and refreshes in the background, so the
    // dashboard never waits on Outlook's (slow) scripting.
    var calRunning = false
    var calError: String?
    var linkCache: [Int: String] = [:]

    func calendarStatus(days: Int, force: Bool) -> [String: Any] {
        let stale = calCache.map { Date().timeIntervalSince($0.0) > 300 } ?? true
        if !calRunning && (force || stale) { refreshCalendar(days: days) }
        var out: [String: Any] = ["events": calCache?.1 ?? [], "refreshing": calRunning]
        if let c = calCache { out["updated"] = c.0.timeIntervalSince1970 }
        if let e = calError { out["error"] = e }
        return out
    }

    // Bulk reads: one Apple Event per property for all matching events (measured on this Mac:
    // 73 series + window events in about 2 s). The per-event "properties of" approach was far
    // slower and is not used. Teams links are fetched only for events not seen before.
    func refreshCalendar(days: Int) {
        calRunning = true
        let src = """
        if application "Microsoft Outlook" is not running then return "NOT_RUNNING"
        set d1 to current date
        set time of d1 to 0
        set d2 to d1 + (\(days) * days)
        with timeout of 300 seconds
            tell application "Microsoft Outlook"
                set r1 to a reference to (every calendar event whose start time ≥ d1 and start time < d2)
                set a to {id of r1, subject of r1, start time of r1, end time of r1, location of r1, all day flag of r1, is recurring of r1, is occurrence of r1, recurrence id of r1}
                set r2 to a reference to (every calendar event whose is recurring is true and is occurrence is false)
                set b to {id of r2, subject of r2, start time of r2, end time of r2, location of r2, all day flag of r2, recurrence of r2}
                return {a, b}
            end tell
        end timeout
        """
        DispatchQueue.main.async {
            let t0 = Date()
            let (res, error) = self.runScript(src)
            let t1 = Date()
            var evs: [[String: Any]]? = nil
            var err: String? = error
            var stats = ""
            if err?.contains("-1712") == true {
                err = "Outlook did not answer in time. If Outlook shows a dialog or a macOS permission prompt is open, answer it; the helper retries automatically."
            }
            if error == nil, let res, res.numberOfItems == 2, let a = res.atIndex(1), let b = res.atIndex(2) {
                func col(_ l: NSAppleEventDescriptor, _ i: Int) -> NSAppleEventDescriptor? { l.atIndex(i) }
                func n(_ l: NSAppleEventDescriptor) -> Int { col(l, 1)?.numberOfItems ?? 0 }
                var cal = Calendar(identifier: .gregorian)
                cal.timeZone = .current
                let from = cal.startOfDay(for: Date())
                let to = cal.date(byAdding: .day, value: days, to: from) ?? from
                var rows: [(id: Int, subject: String, start: Date, end: Date, location: String, allDay: Bool)] = []
                var exceptionStarts: [Date] = []
                for i in stride(from: 1, through: n(a), by: 1) {
                    func v(_ c: Int) -> NSAppleEventDescriptor? { col(a, c)?.atIndex(i) }
                    guard let s = v(3)?.dateValue, let en = v(4)?.dateValue else { continue }
                    let isRec = v(7)?.booleanValue ?? false, isOcc = v(8)?.booleanValue ?? false
                    if isRec && !isOcc { continue }  // series master: produced by expansion below
                    if isOcc, let rid = v(9)?.dateValue { exceptionStarts.append(rid) }
                    rows.append((Int(v(1)?.int32Value ?? 0), v(2)?.stringValue ?? "", s, en, v(5)?.stringValue ?? "", v(6)?.booleanValue ?? false))
                }
                var seriesCount = 0, unparsed = 0
                for i in stride(from: 1, through: n(b), by: 1) {
                    let one = NSAppleEventDescriptor.list()
                    for c in 1...7 { one.insert(col(b, c)?.atIndex(i) ?? NSAppleEventDescriptor.null(), at: c) }
                    guard let m = self.parseMaster(one) else { unparsed += 1; continue }
                    let occ = self.occurrences(m, from: from, to: to)
                    if !occ.isEmpty { seriesCount += 1 }
                    let dur = m.end.timeIntervalSince(m.start)
                    for o in occ where !exceptionStarts.contains(where: { abs($0.timeIntervalSince(o)) < 60 }) {
                        rows.append((m.id, m.subject, o, o.addingTimeInterval(dur), m.location, m.allDay))
                    }
                }
                // Publish the meetings right away; Teams links (slow: one body read per meeting) are
                // filled in afterwards, so the panel never waits on them.
                self.calRows = rows.sorted { $0.start < $1.start }
                evs = self.renderRows()
                let need = Array(Set(rows.map { $0.id })).filter { $0 > 0 && self.linkCache[$0] == nil }
                if !need.isEmpty { self.queue.async { self.fetchLinks(Array(need.prefix(25))) } }
                stats = "\(evs?.count ?? 0) events, \(n(a)) in window, \(n(b)) series (\(seriesCount) active, \(unparsed) unreadable), " +
                    String(format: "query %.1fs, links pending %d", t1.timeIntervalSince(t0), self.calRows.filter { self.linkCache[$0.id] == nil }.count)
            } else if err == nil {
                err = "unexpected reply from Outlook"
            }
            log("calendar refresh: " + (err ?? stats))
            self.queue.async {
                if let evs { self.calCache = (Date(), evs) }
                self.calError = err
                self.calRunning = false
                // after a failure, retry soon instead of waiting for the 5-minute staleness
                if err != nil { self.queue.asyncAfter(deadline: .now() + 30) { if !self.calRunning { self.refreshCalendar(days: days) } } }
            }
        }
    }

    var calRows: [(id: Int, subject: String, start: Date, end: Date, location: String, allDay: Bool)] = []
    var linksRunning = false

    func renderRows() -> [[String: Any]] {
        calRows.map { r in [
            "subject": String(r.subject.prefix(200)), "start": r.start.timeIntervalSince1970,
            "end": r.end.timeIntervalSince1970, "location": String(r.location.prefix(120)),
            "all_day": r.allDay, "join_url": linkCache[r.id] ?? "",
        ] }
    }

    /// Teams links, 5 meetings per Apple Event with a short timeout. Runs on the queue's own
    /// schedule, after the meetings are already shown; each batch updates the cached calendar.
    func fetchLinks(_ ids: [Int]) {
        if linksRunning { return }
        linksRunning = true
        DispatchQueue.main.async {
            let t0 = Date()
            var failed = 0
            for batch in stride(from: 0, to: ids.count, by: 5).map({ Array(ids[$0..<min($0 + 5, ids.count)]) }) {
                let src = """
                with timeout of 45 seconds
                    tell application "Microsoft Outlook"
                        set out to {}
                        repeat with i in {\(batch.map(String.init).joined(separator: ", "))}
                            try
                                set end of out to {i as integer, content of calendar event id i}
                            end try
                        end repeat
                        return out
                    end tell
                end timeout
                """
                let r = self.runScript(src).0
                var got: [Int: String] = [:]
                for j in stride(from: 1, through: r?.numberOfItems ?? 0, by: 1) {
                    if let it = r?.atIndex(j), it.numberOfItems == 2 {
                        got[Int(it.atIndex(1)?.int32Value ?? 0)] = Helper.teamsLink(it.atIndex(2)?.stringValue ?? "")
                    }
                }
                if r == nil { failed += batch.count }
                self.queue.async {
                    for id in batch { self.linkCache[id] = got[id] ?? "" }  // "" = no link, don't retry forever
                    if let c = self.calCache { self.calCache = (c.0, self.renderRows()) }
                }
            }
            log(String(format: "calendar links: %d meetings, %d failed, %.1fs", ids.count, failed, Date().timeIntervalSince(t0)))
            self.queue.async { self.linksRunning = false }
        }
    }

    /// Cheap change detector (one SQL pass): lets the dashboard refresh as soon as mail or
    /// calendar items change, without asking Outlook's scripting anything.
    func changes() -> [String: Any] {
        guard let path = outlookDB() else { return ["error": "Outlook database not readable"] }
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK, let db else { return ["error": "cannot open"] }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 2000)
        let m = query(db, "select max(Record_RecordID), count(*), max(Record_ModDate) from Mail").first ?? []
        let c = query(db, "select max(Record_RecordID), count(*), max(Record_ModDate) from CalendarEvents").first ?? []
        return ["mail": m.joined(separator: "-"), "calendar": c.joined(separator: "-"),
                "calendar_updated": calCache?.0.timeIntervalSince1970 ?? 0, "calendar_refreshing": calRunning]
    }

    // ---------------------------------------------------------------- pairing
    func pair(secret: String, done: @escaping (Int, [String: Any]) -> Void) {
        guard secret.count == 64, secret.allSatisfy({ $0.isHexDigit }) else { return done(400, ["error": "bad secret"]) }
        pairAttempts = pairAttempts.filter { Date().timeIntervalSince($0) < 600 }
        if dialogOpen { return done(429, ["error": "a pairing dialog is already open"]) }
        if pairAttempts.count >= 5 { return done(429, ["error": "too many pairing attempts, wait 10 minutes"]) }
        pairAttempts.append(Date())
        dialogOpen = true
        let code = pairCode(secret)
        log("pairing requested, showing dialog")
        DispatchQueue.global().async {
            var flags: CFOptionFlags = 0
            let msg = "Navin's Mission Control asks for READ-ONLY access to your Outlook mail headers and calendar.\n\n"
                + "Code: \(code.prefix(3)) \(code.suffix(3))\n\n"
                + "Allow only if the dashboard shows the same code. Any other request is not from Mission Control."
            CFUserNotificationDisplayAlert(90, kCFUserNotificationCautionAlertLevel, nil, nil, nil,
                                           "Pair Outlook helper?" as CFString, msg as CFString,
                                           "Deny" as CFString, "Allow" as CFString, nil, &flags)
            let allowed = (flags & 0x3) == CFOptionFlags(kCFUserNotificationAlternateResponse)
            self.queue.async {
                self.dialogOpen = false
                if allowed {
                    self.pairedHash = sha256(secret)
                    self.calCache = nil
                    log("paired")
                    done(200, ["paired": true])
                } else {
                    log("pairing denied")
                    done(403, ["paired": false, "error": "denied on this Mac"])
                }
            }
        }
    }

    func authorized(_ headers: [String: String]) -> Bool {
        guard let p = pairedHash, let a = headers["authorization"], a.hasPrefix("Bearer ") else { return false }
        return constantTimeEqual(sha256(String(a.dropFirst(7))), p)
    }


    // ---------------------------------------------------------------- message body (allow-listed subjects only)
    // Returns the raw source of the NEWEST message whose subject matches one of the prefixes in
    // ~/.config/repo-hub/body-allow.txt (default: "AWS Cost Report"), optionally also matching a sender.
    // That file lives on this Mac, so a compromised container cannot widen what it may read.
    // Bodies are read from Outlook's own message-source file; if that cannot be found, Outlook's
    // scripting "content of message" is used. Read-only. The body is never logged.
    static let bodyAllowPath = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".config/repo-hub/body-allow.txt").path

    static func bodyAllowed(_ subject: String) -> Bool {
        let lines = ((try? String(contentsOfFile: bodyAllowPath, encoding: .utf8)) ?? "aws cost report")
            .split(whereSeparator: \.isNewline).map { $0.trimmingCharacters(in: .whitespaces).lowercased() }
            .filter { !$0.isEmpty && !$0.hasPrefix("#") }
        let s = subject.trimmingCharacters(in: .whitespaces).lowercased()
        return !s.isEmpty && lines.contains { s.hasPrefix($0) }
    }

    static func likeEscape(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "%", with: "\\%").replacingOccurrences(of: "_", with: "\\_")
    }

    func messageBody(subject: String, sender: String, days: Int, skip: Int = 0, spacing: Int = 0, _ c: NWConnection) {
        guard Helper.bodyAllowed(subject) else {
            return reply(c, 403, ["error": "This subject is not allowed. Add its first words on a line of \(Helper.bodyAllowPath) on this Mac."])
        }
        guard let path = outlookDB() else { return reply(c, 500, ["error": "Outlook database not found or not readable"]) }
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK, let db else {
            return reply(c, 500, ["error": "cannot open Outlook database read-only"])
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 3000)
        // Columns of Mail that might point at the message source (names only are ever logged or returned).
        let cols = query(db, "PRAGMA table_info(Mail)").compactMap { $0.count > 1 ? $0[1] : nil }
        let cand = cols.filter { c in
            let l = c.lowercased()
            return (l.contains("path") || l.contains("file") || l.contains("source") || l.contains("body") || l.contains("datafile"))
                && !l.contains("preview") && !l.contains("normalized")
        }.prefix(12)
        let extra = cand.map { ", substr(CAST(m.\(quoteIdent($0)) AS TEXT), 1, 600)" }.joined()
        let sql = """
        select m.Record_RecordID, m.Message_TimeReceived, m.Message_SenderList, m.Message_SenderAddressList,
               m.Message_NormalizedSubject\(extra)
        from Mail m
        where m.Message_TimeReceived >= ? and m.Message_IsOutgoingMessage = 0 and m.Message_MarkedForDelete = 0
          and m.Message_NormalizedSubject like ? escape '\\'
        order by m.Message_TimeReceived desc limit 80
        """
        var st: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &st, nil) == SQLITE_OK else {
            let e = "query failed: " + String(cString: sqlite3_errmsg(db))
            log("message search: " + e)
            return reply(c, 500, ["error": e])
        }
        defer { sqlite3_finalize(st) }
        let tr = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        sqlite3_bind_int64(st, 1, Int64(Date().timeIntervalSince1970) - Int64(days) * 86400)
        sqlite3_bind_text(st, 2, "%" + Helper.likeEscape(subject) + "%", -1, tr)
        func text(_ i: Int32) -> String { sqlite3_column_text(st, i).map { String(cString: $0) } ?? "" }
        // Newest messages whose subject matches. A sender filter picks the newest of those from that sender; if none
        // is, the newest subject match is used (the subject allow-list is what limits what can be read).
        var rows: [(rid: Int64, received: Int64, fromName: String, from: String, subject: String, values: [String])] = []
        while sqlite3_step(st) == SQLITE_ROW {
            rows.append((sqlite3_column_int64(st, 0), sqlite3_column_int64(st, 1), String(text(2).prefix(200)), String(text(3).prefix(200)),
                         String(text(4).prefix(300)), (0..<cand.count).map { text(Int32(5 + $0)) }))
        }
        let want = sender.lowercased()
        let bySender = want.isEmpty ? rows : rows.filter { $0.from.lowercased().contains(want) || $0.fromName.lowercased().contains(want) }
        log("message search: \(rows.count) subject matches in \(days) days, \(bySender.count) also match the sender filter")
        // skip = 0 is the newest report; 1, 2, ... are older ones at least `spacing` days apart (a daily email that
        // says "Last 7 Days" overlaps its neighbours, so only one per week is a new data point)
        var chosen: [(rid: Int64, received: Int64, fromName: String, from: String, subject: String, values: [String])] = []
        for r in (bySender.isEmpty ? rows : bySender) where chosen.last.map({ $0.received - r.received >= Int64(spacing) * 86400 }) ?? true { chosen.append(r) }
        guard skip < chosen.count, let pick = Optional(chosen[skip]) else {
            if skip > 0 { return reply(c, 404, ["error": "No older report than #\(skip) in the last \(days) days"]) }
            return reply(c, 404, ["error": "No message whose subject contains that text in the last \(days) days. Subject searched: \(subject)"])
        }
        let rid = pick.rid, received = pick.received
        let meta: [String: Any] = ["received": received, "from_name": pick.fromName, "from": pick.from, "subject": pick.subject,
                                    "sender_matched": !bySender.isEmpty, "subject_matches": rows.count]
        let values = pick.values
        let profileDir = URL(fileURLWithPath: path).deletingLastPathComponent().deletingLastPathComponent()
        let dataDir = profileDir.appendingPathComponent("Data")
        let fm = FileManager.default

        func readIfInside(_ url: URL) -> String? {
            let u = url.standardizedFileURL.resolvingSymlinksInPath()
            guard u.path.hasPrefix(profilesDir.standardizedFileURL.resolvingSymlinksInPath().path + "/"),
                  let a = try? fm.attributesOfItem(atPath: u.path), (a[.type] as? FileAttributeType) == .typeRegular,
                  let n = a[.size] as? Int, n > 0, n <= 3_000_000, let d = try? Data(contentsOf: u) else { return nil }
            return String(decoding: d, as: UTF8.self)
        }
        func answer(_ how: String, _ raw: String) {
            log("message body: \(raw.utf8.count) bytes via \(how)")
            var out = meta; out["raw"] = raw; out["how"] = how
            reply(c, 200, out)
        }
        // 1) a path stored in the database row, 2) the file Outlook names after the record id
        for v in values where !v.isEmpty {
            let rel = v.trimmingCharacters(in: .whitespacesAndNewlines)
            for base in [dataDir, profileDir] {
                let url = rel.hasPrefix("/") ? URL(fileURLWithPath: rel) : base.appendingPathComponent(rel)
                if let raw = readIfInside(url) { return answer("file(db path)", raw) }
            }
        }
        let srcRoot = dataDir.appendingPathComponent("Message Sources")
        if let dirs = try? fm.contentsOfDirectory(atPath: srcRoot.path) {
            for d in dirs.prefix(4000) {
                let sub = srcRoot.appendingPathComponent(d)
                guard let files = try? fm.contentsOfDirectory(atPath: sub.path) else { continue }
                if let f = files.first(where: { $0 == "\(rid)" || $0.hasPrefix("\(rid).") }), let raw = readIfInside(sub.appendingPathComponent(f)) {
                    return answer("file(Message Sources)", raw)
                }
            }
        }
        // 3) Outlook's scripting (needs Outlook running and the Automation permission)
        log("message body: no source file found (columns checked: \(cand.joined(separator: ", "))); trying Outlook scripting")
        let src = """
        if application "Microsoft Outlook" is not running then return "NOT_RUNNING"
        with timeout of 90 seconds
            tell application "Microsoft Outlook" to return content of message id \(rid)
        end timeout
        """
        DispatchQueue.main.async {
            let (res, err) = self.runScript(src)
            if let raw = res?.stringValue, !raw.isEmpty {
                return answer("scripting", String(raw.prefix(3_000_000)))
            }
            self.reply(c, 502, ["error": err ?? "Outlook returned no body",
                                "hint": "No message-source file found. Columns checked: \(cand.joined(separator: ", ")); source folder \(fm.fileExists(atPath: srcRoot.path) ? "exists" : "missing")."])
        }
    }

    // ---------------------------------------------------------------- tiny HTTP/1.1 over NWConnection
    func start() throws {
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: helperPort)!)
        params.allowLocalEndpointReuse = true
        let listener = try NWListener(using: params)
        listener.newConnectionHandler = { [weak self] c in self?.accept(c) }
        listener.stateUpdateHandler = { s in log("listener \(s)") }
        listener.start(queue: queue)
    }

    func accept(_ c: NWConnection) {
        c.start(queue: queue)
        read(c, Data())
    }

    func read(_ c: NWConnection, _ buf: Data) {
        c.receive(minimumIncompleteLength: 1, maximumLength: 16384) { [weak self] data, _, finished, error in
            guard let self else { return }
            var b = buf
            if let data { b.append(data) }
            if b.count > 16384 { return self.reply(c, 413, ["error": "too large"]) }
            if let req = self.parse(b) { return self.route(c, req) }
            if finished || error != nil { c.cancel() } else { self.read(c, b) }
        }
    }

    struct Req { let method: String; let path: String; let query: [String: String]; let headers: [String: String]; let body: Data }

    func parse(_ b: Data) -> Req? {
        guard let sep = b.range(of: Data("\r\n\r\n".utf8)) else { return nil }
        guard let head = String(data: b[..<sep.lowerBound], encoding: .utf8) else { return nil }
        var lines = head.components(separatedBy: "\r\n")
        let first = lines.removeFirst().split(separator: " ")
        guard first.count >= 2 else { return nil }
        var headers: [String: String] = [:]
        for l in lines { if let i = l.firstIndex(of: ":") { headers[l[..<i].lowercased()] = l[l.index(after: i)...].trimmingCharacters(in: .whitespaces) } }
        let len = Int(headers["content-length"] ?? "0") ?? 0
        let body = b[sep.upperBound...]
        guard body.count >= len else { return nil }
        let comps = URLComponents(string: String(first[1]))
        var q: [String: String] = [:]
        for it in comps?.queryItems ?? [] { q[it.name] = it.value ?? "" }
        return Req(method: String(first[0]), path: comps?.path ?? "/", query: q, headers: headers, body: Data(body.prefix(len)))
    }

    func route(_ c: NWConnection, _ r: Req) {
        let days = min(max(Int(r.query["days"] ?? "") ?? 7, 1), 31)
        // Web pages in a browser must not be able to poke the helper (e.g. to spam pairing dialogs):
        // browsers always send Origin on cross-site POSTs and cannot add custom headers without a
        // CORS preflight, which this helper never answers.
        if r.path != "/health" && (r.headers["origin"] != nil || r.headers["x-mission-control"] != "1") {
            return reply(c, 403, ["error": "forbidden"])
        }
        if r.path != "/health" && r.path != "/changes" { log("\(r.method) \(r.path) \(authorized(r.headers) ? "paired" : "unpaired")") }
        switch (r.method, r.path) {
        case ("GET", "/health"):
            reply(c, 200, ["ok": true, "paired": pairedHash != nil])
        case ("POST", "/pair"):
            let obj = (try? JSONSerialization.jsonObject(with: r.body)) as? [String: Any]
            pair(secret: obj?["secret"] as? String ?? "") { code, body in self.reply(c, code, body) }
        case ("GET", "/mail"):
            guard authorized(r.headers) else { return reply(c, 401, ["error": "not paired"]) }
            let limit = min(max(Int(r.query["limit"] ?? "") ?? 500, 1), 6000)
            reply(c, 200, mail(days: days, limit: limit))
        case ("GET", "/secret"), ("POST", "/secret"), ("POST", "/secret/delete"):
            guard authorized(r.headers) else { return reply(c, 401, ["error": "not paired"]) }
            let obj = (try? JSONSerialization.jsonObject(with: r.body)) as? [String: Any]
            let name = (r.method == "GET" ? r.query["name"] : obj?["name"] as? String) ?? ""
            guard vaultNames.contains(name) else { return reply(c, 400, ["error": "unknown secret"]) }
            if r.path == "/secret/delete" {
                vaultDelete(name); log("vault: \(name) deleted"); return reply(c, 200, ["ok": true])
            }
            if r.method == "GET" {
                guard let v = vaultGet(name) else { return reply(c, 404, ["error": "not stored"]) }
                return reply(c, 200, ["value": v])
            }
            let v = obj?["value"] as? String ?? ""
            guard (16...1200).contains(v.count), !v.contains(where: { $0.isWhitespace }) else {
                return reply(c, 400, ["error": "bad value"])
            }
            let ok = vaultSet(name, v)
            log("vault: \(name) \(ok ? "stored" : "store FAILED")")
            reply(c, ok ? 200 : 500, ok ? ["ok": true] : ["error": "Keychain write failed"])
        case ("GET", "/calendar"):
            guard authorized(r.headers) else { return reply(c, 401, ["error": "not paired"]) }
            reply(c, 200, calendarStatus(days: min(days, 7), force: r.query["refresh"] == "1"))
        case ("GET", "/message"):
            guard authorized(r.headers) else { return reply(c, 401, ["error": "not paired"]) }
            messageBody(subject: r.query["subject"] ?? "", sender: r.query["sender"] ?? "", days: min(max(Int(r.query["days"] ?? "") ?? 14, 1), 60),
                        skip: min(max(Int(r.query["skip"] ?? "") ?? 0, 0), 11), spacing: min(max(Int(r.query["spacing"] ?? "") ?? 0, 0), 30), c)
        case ("GET", "/changes"):
            guard authorized(r.headers) else { return reply(c, 401, ["error": "not paired"]) }
            reply(c, 200, changes())
        default:
            reply(c, 404, ["error": "not found"])
        }
    }

    func reply(_ c: NWConnection, _ code: Int, _ obj: [String: Any]) {
        let body = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data("{}".utf8)
        var h = "HTTP/1.1 \(code) X\r\nContent-Type: application/json\r\nContent-Length: \(body.count)\r\n"
        h += "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        c.send(content: Data(h.utf8) + body, completion: .contentProcessed { _ in c.cancel() })
    }
}

func serve() -> Never {
    let h = Helper()
    do { try h.start() } catch { log("cannot listen on 127.0.0.1:\(helperPort): \(error)"); exit(1) }
    log("serving on 127.0.0.1:\(helperPort), database \(h.outlookDB() == nil ? "NOT readable" : "readable")")
    dispatchMain()
}

let args = Array(CommandLine.arguments.dropFirst())
if let i = args.firstIndex(of: "--out"), i + 1 < args.count {
    // Write output to a private file (0600) instead of stdout; used when launched by launchd.
    let path = args[i + 1]
    FileManager.default.createFile(atPath: path, contents: nil, attributes: [.posixPermissions: 0o600])
    if let h = FileHandle(forWritingAtPath: path) { dup2(h.fileDescriptor, STDOUT_FILENO) }
}
setvbuf(stdout, nil, _IOLBF, 0)
switch args.first {
case "probe": exit(probe())
case "locate": exit(locate())
case "serve": serve()
case "selftest-recurrence":
    // Expands synthetic series (no Outlook involved) over a fixed window and prints the dates.
    let h = Helper()
    var cal = Calendar(identifier: .gregorian); cal.timeZone = .current
    func d(_ y: Int, _ m: Int, _ day: Int, _ hh: Int = 9) -> Date { cal.date(from: DateComponents(year: y, month: m, day: day, hour: hh))! }
    let from = d(2026, 12, 28, 0), to = d(2027, 1, 18, 0)
    func M(_ name: String, _ type: String, _ start: Date, interval: Int = 1, days: Set<Int> = [], dom: Int = 0, month: Int = 0,
           ordinal: Int = 0, endType: String = "eNEt", endDate: Date? = nil, endCount: Int = 0) -> Helper.Master {
        Helper.Master(id: 1, subject: name, start: start, end: start.addingTimeInterval(1800), location: "", allDay: false, type: type,
                      interval: interval, seriesStart: start, endType: endType, endDate: endDate, endCount: endCount, days: days,
                      dayOfMonth: dom, month: month, ordinal: ordinal)
    }
    let f = DateFormatter(); f.dateFormat = "EEE MMM d HH:mm"
    for m in [M("weekly Mon/Wed/Fri since 2025", "eRwp", d(2025, 1, 6), days: [2, 4, 6]),
              M("every 2 weeks Tue", "eRwp", d(2026, 12, 1, 14), interval: 2, days: [3]),
              M("daily every 3 days", "eRdp", d(2026, 12, 20, 8), interval: 3),
              M("monthly on the 31st", "eRam", d(2026, 10, 31, 10), dom: 31),
              M("2nd Tuesday monthly", "eRrm", d(2026, 1, 13, 11), days: [3], ordinal: 2),
              M("last Friday monthly", "eRrm", d(2026, 1, 30, 16), days: [6], ordinal: 5),
              M("yearly Jan 5", "eRay", d(2020, 1, 5, 12), dom: 5, month: 1),
              M("weekdays, ends after 5", "eRwp", d(2026, 12, 28, 9), days: [2, 3, 4, 5, 6], endType: "eENt", endCount: 5),
              M("weekly Thu, ended Dec 1", "eRwp", d(2026, 1, 1, 9), days: [5], endType: "eEDt", endDate: d(2026, 12, 1))] {
        print(m.subject, "->", h.occurrences(m, from: from, to: to).map { f.string(from: $0) })
    }
    exit(0)
default:
    print("usage: mission-outlook-helper probe|locate [--out FILE]")
    exit(64)
}
