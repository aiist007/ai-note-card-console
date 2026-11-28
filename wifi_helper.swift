import CoreWLAN
import Foundation

func sh(_ path: String, _ args: [String]) -> String {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: path)
    p.arguments = args
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = pipe
    do { try p.run(); p.waitUntilExit() } catch { return "" }
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    return String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
}

func ip() -> String { sh("/usr/sbin/ipconfig", ["getifaddr", "en0"]) }

func emit(_ d: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: d),
       let s = String(data: data, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

func status() -> [String: Any] {
    let iface = CWWiFiClient.shared().interface()
    return [
        "iface": iface?.interfaceName ?? "",
        "power": iface?.powerOn() ?? false,
        "ssid": iface?.ssid() ?? "",
        "ip": ip(),
    ]
}

func restore(_ iface: CWInterface) -> Bool {
    do {
        try iface.setPower(false)
        Thread.sleep(forTimeInterval: 2)
        try iface.setPower(true)
        for _ in 0..<60 {
            Thread.sleep(forTimeInterval: 0.5)
            let addr = ip()
            if !addr.isEmpty && !addr.hasPrefix("192.168.4.") { return true }
        }
    } catch {
        return false
    }
    return false
}

let args = CommandLine.arguments
guard args.count >= 2 else { emit(["ok": false, "error": "usage"]); exit(1) }
guard let iface = CWWiFiClient.shared().interface() else {
    emit(["ok": false, "error": "no iface"]); exit(1)
}

switch args[1] {
case "join-file":
    guard args.count >= 3,
          let data = FileManager.default.contents(atPath: args[2]),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let ssid = obj["ssid"] as? String,
          let password = obj["password"] as? String else {
        emit(["ok": false, "error": "bad creds"]); exit(1)
    }
    do {
        if !iface.powerOn() { try iface.setPower(true) }
        var net: CWNetwork? = nil
        for _ in 0..<60 {
            let nets = try iface.scanForNetworks(withName: ssid)
            if let found = nets.first(where: { $0.ssid == ssid }) {
                net = found
                break
            }
            Thread.sleep(forTimeInterval: 0.5)
        }
        guard let net else {
            emit(["ok": false, "error": "AP not found", "status": status()]); exit(1)
        }
        try iface.associate(to: net, password: password)
        var ok = false
        for _ in 0..<120 {
            Thread.sleep(forTimeInterval: 0.5)
            if ip().hasPrefix("192.168.4.") { ok = true; break }
        }
        if !ok { _ = restore(iface) }
        emit(["ok": ok, "status": status()])
        exit(ok ? 0 : 1)
    } catch {
        let restored = restore(iface)
        emit(["ok": false, "error": "\(error)", "restored": restored, "status": status()])
        exit(1)
    }
case "restore":
    let ok = restore(iface)
    emit(["ok": ok, "status": status()])
    exit(ok ? 0 : 1)
case "status":
    emit(["ok": true, "status": status()])
default:
    emit(["ok": false, "error": "unknown"])
}
