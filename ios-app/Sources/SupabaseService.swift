import Foundation
import SwiftUI

@MainActor
final class SignalStore: ObservableObject {
    @Published var signals: [RUSignal] = []
    @Published var alerts: [RUAlertEvent] = []
    @Published var selected: RUSignal?
    @Published var statusMessage: String = "等待同步 Supabase..."
    @Published var isLoading: Bool = false

    @AppStorage("supabase_url") var supabaseUrl: String = ""
    @AppStorage("supabase_anon") var supabaseAnonKey: String = ""

    private let cacheKey = "cached_ru_signals_data"
    private let alertsCacheKey = "cached_ru_alerts_data"

    init() {
        loadCache()
    }

    func loadCache() {
        if let data = UserDefaults.standard.data(forKey: cacheKey),
           let decoded = try? JSONDecoder().decode([RUSignal].self, from: data),
           !decoded.isEmpty {
            signals = decoded
            selected = decoded.first
            statusMessage = "已加载离线缓存 · 共 \(decoded.count) 条"
        }
        if let alertData = UserDefaults.standard.data(forKey: alertsCacheKey),
           let decodedAlerts = try? JSONDecoder().decode([RUAlertEvent].self, from: alertData) {
            alerts = decodedAlerts
        }
    }

    private func makeRequest(url: URL, anon: String) -> URLRequest {
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 12
        req.setValue(anon, forHTTPHeaderField: "apikey")
        if !anon.hasPrefix("sb_") {
            req.setValue("Bearer \(anon)", forHTTPHeaderField: "Authorization")
        }
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        return req
    }

    func refresh() async {
        let base = supabaseUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let anon = supabaseAnonKey.trimmingCharacters(in: .whitespacesAndNewlines)

        guard !base.isEmpty, !anon.isEmpty else {
            statusMessage = "请点击右上角设置 Supabase URL 与 Anon Key"
            return
        }
        guard let sigUrl = URL(string: "\(base)/rest/v1/ru_signals?select=*&order=created_at.desc&limit=5") else {
            statusMessage = "Supabase URL 格式无效"
            return
        }

        isLoading = true
        statusMessage = "同步 Supabase 中..."
        defer { isLoading = false }

        do {
            let (data, response) = try await URLSession.shared.data(for: makeRequest(url: sigUrl, anon: anon))
            if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                let body = String(data: data, encoding: .utf8) ?? ""
                statusMessage = "拉取失败 (HTTP \(http.statusCode)): \(body.prefix(60))"
                return
            }
            let decoded = try JSONDecoder().decode([RUSignal].self, from: data)
            UserDefaults.standard.set(data, forKey: cacheKey)
            signals = decoded
            if let first = decoded.first {
                selected = first
            }

            // 并行/附加拉取最新 3 条重要位置预警（失败不影响主信号展示）
            if let alertUrl = URL(string: "\(base)/rest/v1/ru_alert_events?select=*&order=created_at.desc&limit=3") {
                if let (aData, aResp) = try? await URLSession.shared.data(for: makeRequest(url: alertUrl, anon: anon)),
                   let aHttp = aResp as? HTTPURLResponse, (200...299).contains(aHttp.statusCode),
                   let decodedAlerts = try? JSONDecoder().decode([RUAlertEvent].self, from: aData) {
                    UserDefaults.standard.set(aData, forKey: alertsCacheKey)
                    alerts = decodedAlerts
                }
            }

            if signals.isEmpty {
                statusMessage = "连接成功，ru_signals 暂无记录"
            } else {
                statusMessage = "同步成功 · 信号 \(signals.count) 条 · 预警 \(alerts.count) 条"
            }
        } catch {
            statusMessage = "同步失败（保留离线缓存）: \(error.localizedDescription)"
        }
    }
}
