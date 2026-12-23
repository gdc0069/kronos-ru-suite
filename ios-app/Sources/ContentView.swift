import SwiftUI
import UIKit

struct ContentView: View {
    @StateObject private var store = SignalStore()
    @State private var showSettings = false
    @State private var copiedToast = false

    private let bgDark = Color(red: 0.043, green: 0.059, blue: 0.090)
    private let cardBg = Color(red: 0.075, green: 0.102, blue: 0.149)

    var body: some View {
        NavigationStack {
            ZStack {
                bgDark.ignoresSafeArea()

                ScrollView {
                    VStack(spacing: 12) {
                        statusHeader

                        if let s = store.selected {
                            heroCard(s)
                            metricsCard(s)
                            chartCard(s)
                            briefCard(s)
                            historySection
                        } else {
                            emptyPlaceholder
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.bottom, 28)
                }
                .refreshable {
                    await store.refresh()
                }
            }
            .navigationTitle("Kronos RU 橡胶主力")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .navigationBarTrailing) {
                    HStack(spacing: 12) {
                        Button {
                            Task { await store.refresh() }
                        } label: {
                            Image(systemName: "arrow.clockwise")
                        }
                        .disabled(store.isLoading)

                        Button {
                            showSettings = true
                        } label: {
                            Image(systemName: "gearshape")
                        }
                    }
                }
            }
            .sheet(isPresented: $showSettings) {
                SettingsSheet(store: store)
            }
            .task {
                await store.refresh()
            }
        }
    }

    private var statusHeader: some View {
        HStack {
            Text(store.statusMessage)
                .font(.caption)
                .foregroundColor(.gray)
            Spacer()
            if store.isLoading {
                ProgressView().scaleEffect(0.75)
            }
        }
        .padding(.top, 4)
    }

    private func heroCard(_ s: RUSignal) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(s.contract)
                    .font(.headline.bold())
                    .foregroundColor(.white)
                Spacer()
                Text("\(s.timeframe) · \(s.modeLabel) · \(s.barTime)")
                    .font(.caption)
                    .foregroundColor(.gray)
            }

            HStack(alignment: .center) {
                Text(fmtInt(s.lastPrice))
                    .font(.system(size: 34, weight: .bold, design: .monospaced))
                    .foregroundColor(.white)
                Spacer()
                Text("\(s.directionLabel) \(s.confidence)%")
                    .font(.subheadline.bold())
                    .foregroundColor(.white)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 7)
                    .background(s.directionColor)
                    .cornerRadius(8)
            }

            Text("Kronos-base: \(s.kronosConsensus) → 目标 \(fmtInt(s.kronosPredClose))（区间 \(fmtInt(s.kronosPredLow)) ~ \(fmtInt(s.kronosPredHigh))）")
                .font(.caption)
                .foregroundColor(.cyan)
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    private func metricsCard(_ s: RUSignal) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                metricCell("建议入场", "\(fmtInt(s.entryLow))-\(fmtInt(s.entryHigh))", .white)
                metricCell("止损位", fmtInt(s.stopLoss), .green)
                metricCell("盈亏比", (s.rrRatio ?? 0) > 0 ? String(format: "1 : %.2f", s.rrRatio ?? 0) : "--", .white)
            }
            HStack {
                metricCell("止盈 T1/T2", "\(fmtInt(s.tp1)) / \(fmtInt(s.tp2))", .red)
                metricCell("阻力 R1/R2", "\(fmtInt(s.r1)) / \(fmtInt(s.r2))", .white)
                metricCell("支撑 S1/S2", "\(fmtInt(s.s1)) / \(fmtInt(s.s2))", .white)
            }
            Divider().background(Color.white.opacity(0.1))
            let oiVal = Int((s.oiChange ?? 0).rounded())
            let oiSign = oiVal >= 0 ? "+\(oiVal)" : "\(oiVal)"
            Text("通道:\(s.donchianSignal) | 量比:\(String(format: "%.2fx", s.volRatio ?? 0)) | OI:\(oiSign) | MACD:\(String(format: "%.1f", s.macdHist ?? 0)) | RSI:\(String(format: "%.1f", s.rsi14 ?? 50))")
                .font(.caption2)
                .foregroundColor(.gray)
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    private func metricCell(_ title: String, _ value: String, _ color: Color) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption2).foregroundColor(.gray)
            Text(value).font(.system(size: 13.5, weight: .bold, design: .monospaced)).foregroundColor(color)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func chartCard(_ s: RUSignal) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Kronos 未来 1H 推演路径（中位线 + 区间带）")
                .font(.caption)
                .foregroundColor(.gray)
            ForecastChartView(signal: s)
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    private func briefCard(_ s: RUSignal) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("精简交易战报")
                    .font(.subheadline.bold())
                    .foregroundColor(.white)
                Spacer()
                Button(copiedToast ? "已复制" : "复制战报") {
                    UIPasteboard.general.string = s.summaryText
                    copiedToast = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                        copiedToast = false
                    }
                }
                .font(.caption)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(Color.white.opacity(0.12))
                .foregroundColor(.white)
                .cornerRadius(6)
            }

            Text(s.summaryText)
                .font(.footnote)
                .foregroundColor(.white)
                .lineSpacing(4)

            Text("风险：\(s.riskNote)")
                .font(.caption)
                .foregroundColor(Color(red: 0.99, green: 0.65, blue: 0.65))
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color(red: 0.16, green: 0.07, blue: 0.08))
                .cornerRadius(8)
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    private var historySection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("历史推演记录（点击切换详情）")
                .font(.caption)
                .foregroundColor(.gray)
                .padding(.top, 4)

            ForEach(store.signals) { item in
                Button {
                    store.selected = item
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.barTime).font(.caption).foregroundColor(.white)
                            Text(item.modeLabel).font(.caption2).foregroundColor(.gray)
                        }
                        Spacer()
                        Text("\(fmtInt(item.lastPrice)) → \(fmtInt(item.kronosPredClose))")
                            .font(.system(size: 12.5, design: .monospaced))
                            .foregroundColor(.white)
                        Text(item.directionLabel)
                            .font(.caption2.bold())
                            .foregroundColor(.white)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(item.directionColor)
                            .cornerRadius(6)
                    }
                    .padding(11)
                    .background(cardBg)
                    .cornerRadius(10)
                    .overlay(
                        RoundedRectangle(cornerRadius: 10)
                            .stroke(store.selected?.id == item.id ? Color.cyan : Color.white.opacity(0.06))
                    )
                }
            }
        }
    }

    private var emptyPlaceholder: some View {
        VStack(spacing: 12) {
            Text("尚未拉取到 RU 信号")
                .font(.headline)
                .foregroundColor(.white)
            Text("请点击右上角齿轮图标填入 Supabase URL 和 Anon Key，并确保 GCP 后端已至少运行一次。")
                .font(.caption)
                .foregroundColor(.gray)
                .multilineTextAlignment(.center)
            Button("配置 Supabase") {
                showSettings = true
            }
            .buttonStyle(.borderedProminent)
        }
        .padding(24)
        .frame(maxWidth: .infinity)
        .background(cardBg)
        .cornerRadius(12)
    }

    private func fmtInt(_ v: Double?) -> String {
        guard let v = v, v > 0 else { return "--" }
        return "\(Int(v.rounded()))"
    }
}

struct SettingsSheet: View {
    @ObservedObject var store: SignalStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section("Supabase 只读连接配置") {
                    TextField("https://xxxx.supabase.co", text: $store.supabaseUrl)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("Anon Key（公钥）", text: $store.supabaseAnonKey)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                }
                Section {
                    Text("客户端仅使用 Supabase Anon Key 执行只读查询（受 RLS 保护），不会暴露写入密钥。")
                        .font(.caption)
                        .foregroundColor(.gray)
                }
            }
            .navigationTitle("连接设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存并同步") {
                        dismiss()
                        Task { await store.refresh() }
                    }
                }
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }
}
