import Foundation
import SwiftUI

@MainActor
final class SignalStore: ObservableObject {
    @Published var signals: [RUSignal] = []
    @Published var selected: RUSignal?
    @Published var statusMessage: String = "等待同步 Supabase..."
    @Published var isLoading: Bool = false

    @AppStorage("supabase_url") var supabaseUrl: String = ""
    @AppStorage("supabase_anon") var supabaseAnonKey: String = ""

    private let cacheKey = "cached_ru_signals_data"

    init() {
        loadCache()
    }

    func loadCache() {
        guard let data = UserDefaults.standard.data(forKey: cacheKey) else { return }
        if let decoded = try? JSONDecoder().decode([RUSignal].self, from: data), !decoded.isEmpty {
            signals = decoded
            selected = decoded.first
            statusMessage = "已加载离线缓存 · 共 \(decoded.count) 条"
        }
    }

    func refresh() async {
        let base = supabaseUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let anon = supabaseAnonKey.trimmingCharacters(in: .whitespacesAndNewlines)

        guard !base.isEmpty, !anon.isEmpty else {
            statusMessage = "请点击右上角设置 Supabase URL 与 Anon Key"
            return
        }
        guard let url = URL(string: "\(base)/rest/v1/ru_signals?select=*&order=created_at.desc&limit=20") else {
            statusMessage = "Supabase URL 格式无效"
            return
        }

        isLoading = true
        statusMessage = "同步 Supabase 中..."
        defer { isLoading = false }

        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 12
        req.setValue(anon, forHTTPHeaderField: "apikey")
        if !anon.hasPrefix("sb_") {
            req.setValue("Bearer \(anon)", forHTTPHeaderField: "Authorization")
        }
        req.setValue("application/json", forHTTPHeaderField: "Accept")

        do {
            let (data, response) = try await URLSession.shared.data(for: req)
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
                statusMessage = "同步成功 · 共 \(decoded.count) 条记录"
            } else {
                statusMessage = "连接成功，ru_signals 暂无记录"
            }
        } catch {
            statusMessage = "同步失败（保留离线缓存）: \(error.localizedDescription)"
        }
    }
}
