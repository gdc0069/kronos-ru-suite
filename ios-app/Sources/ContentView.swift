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
                            visualChartCard(s)
                            if let pf = s.pathForecast, pf.isReady {
                                pathForecastCard(pf, fallbackRisk: s.riskNote)
                            }
                            if (s.optionsContext?.isReady == true) || (s.marketContext?.isReady == true) {
                                optionsAndMarketCard(s)
                            }
                            conclusionCard(s)
                            if !store.alerts.isEmpty {
                                alertsSection
                            }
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
            .navigationTitle("Kronos RU 主力 · 期货×期权")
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

    /// 【1. 图片主卡】合约、现价、四态徽章 + Kronos 16H 轨迹与期权墙图
    private func visualChartCard(_ s: RUSignal) -> some View {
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
                    .font(.system(size: 32, weight: .bold, design: .monospaced))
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

            Text("Kronos 16H：\(s.kronosConsensus) → 目标 \(fmtInt(s.kronosPredClose))（区间 \(fmtInt(s.kronosPredLow)) ~ \(fmtInt(s.kronosPredHigh))）")
                .font(.caption)
                .foregroundColor(.cyan)

            ForecastChartView(signal: s)
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    /// 【2. 未来大概率路径推演卡】
    private func pathForecastCard(_ pf: PathForecast, fallbackRisk: String) -> some View {
        let pProb = pf.primaryProb ?? 70
        let aProb = pf.altProb ?? (100 - pProb)
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("未来大概率路径推演")
                    .font(.subheadline.bold())
                    .foregroundColor(.white)
                Spacer()
                Text("主路径 \(pProb)%")
                    .font(.caption.bold())
                    .foregroundColor(.white)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color(red: 0.388, green: 0.400, blue: 0.945))
                    .cornerRadius(6)
            }

            Text(pf.headline ?? "")
                .font(.subheadline.bold())
                .foregroundColor(.yellow)

            if let primary = pf.primaryPath, !primary.isEmpty {
                Text("▶ 主路径：\(primary)")
                    .font(.caption)
                    .foregroundColor(.white)
                    .lineSpacing(4)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Text("⚠ 尾部风险（\(aProb)%）：\((pf.altPath?.isEmpty == false ? pf.altPath! : fallbackRisk))")
                .font(.caption)
                .foregroundColor(Color(red: 0.99, green: 0.90, blue: 0.54))
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color(red: 0.15, green: 0.12, blue: 0.05))
                .cornerRadius(8)
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    /// 【3. 期权微结构 & 四维现货卡】
    private func optionsAndMarketCard(_ s: RUSignal) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("期权微结构 & 四维现货")
                .font(.subheadline.bold())
                .foregroundColor(.white)

            if let opt = s.optionsContext, opt.isReady {
                HStack {
                    metricCell("Call Wall(强压)", "\(fmtInt(opt.callWall))(\(opt.callWallOi ?? 0)手)", .purple)
                    metricCell("Max Pain(痛点)", fmtInt(opt.maxPain), .yellow)
                    metricCell("Put Wall(托底)", "\(fmtInt(opt.putWall))(\(opt.putWallOi ?? 0)手)", .mint)
                }
                HStack {
                    metricCell("逼空红线", fmtInt(opt.gammaTrigger), .red)
                    metricCell("活跃PCR / DTE", String(format: "%.2f / %d天", opt.pcrOi ?? 0, opt.dte ?? 0), .white)
                    metricCell("平值 IV", String(format: "%.1f%%", opt.atmIv ?? 0), .cyan)
                }
                let optStrat = (s.pathForecast?.optionPlan?.isEmpty == false)
                    ? s.pathForecast!.optionPlan!
                    : (opt.suggestedStrategy?.brief ?? opt.gammaRegimeLabel ?? "")
                if !optStrat.isEmpty {
                    Text("期权策略：\(optStrat)")
                        .font(.caption)
                        .foregroundColor(Color(red: 0.91, green: 0.84, blue: 1.0))
                        .padding(9)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color(red: 0.12, green: 0.08, blue: 0.19))
                        .cornerRadius(8)
                }
            }

            if let mkt = s.marketContext, mkt.isReady {
                Text(formatMarketLine(mkt))
                    .font(.caption)
                    .foregroundColor(.gray)
                    .lineSpacing(3)
            }
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    private func formatMarketLine(_ mkt: MarketContext) -> String {
        var segs: [String] = []
        if let v = mkt.ruBrSpread { segs.append("RU-BR \(Int(v.rounded()))") }
        if let w = mkt.ruWarrantTons {
            let chgStr = mkt.ruWarrantChg.map { String(format: "(%+.0f)", $0) } ?? ""
            segs.append("仓单 \(Int(w.rounded()))吨\(chgStr)")
        }
        var line1 = "四维现货：" + segs.joined(separator: " ｜ ")
        if let net = mkt.top20NetLong {
            let chgStr = mkt.top20NetLongChg.map { String(format: "（日变 %+.0f）", $0) } ?? ""
            line1 += "\n前20席位：净多 \(Int(net.rounded()))\(chgStr)"
        }
        return line1
    }

    /// 【4. 文字结论与交易思路卡】
    private func conclusionCard(_ s: RUSignal) -> some View {
        let stance = s.resolvedStance
        let showTradeRow = (stance != "FLAT") && ((s.entryLow ?? 0) > 0 || (s.entryHigh ?? 0) > 0)
        let entryTitle = (stance == "BOTH" && (s.stopLoss ?? 0) <= 0) ? "震荡区间" : "入场区间"

        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("交易结论与执行点位")
                    .font(.subheadline.bold())
                    .foregroundColor(.white)
                Spacer()
                Button(copiedToast ? "已复制" : "复制") {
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
                .font(.subheadline)
                .foregroundColor(.white)
                .lineSpacing(5)
                .fixedSize(horizontal: false, vertical: true)

            Divider().background(Color.white.opacity(0.1))

            if showTradeRow {
                HStack {
                    metricCell(entryTitle, "\(fmtInt(s.entryLow))-\(fmtInt(s.entryHigh))", .white)
                    metricCell("止损位", fmtInt(s.stopLoss), (s.stopLoss ?? 0) > 0 ? .green : .gray)
                    metricCell("止盈 T1/T2", (s.tp1 ?? 0) > 0 ? "\(fmtInt(s.tp1)) / \(fmtInt(s.tp2))" : "--", (s.tp1 ?? 0) > 0 ? .red : .gray)
                }
            }

            HStack {
                metricCell("阻力 R1/R2", "\(fmtInt(s.r1)) / \(fmtInt(s.r2))", .white)
                metricCell("支撑 S1/S2", "\(fmtInt(s.s1)) / \(fmtInt(s.s2))", .white)
                metricCell("盈亏比", (s.rrRatio ?? 0) > 0 ? String(format: "1 : %.2f", s.rrRatio ?? 0) : "--", .white)
            }

            Text("纪律：\(s.riskNote)")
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

    /// 【5. 重要位置实时预警卡】
    private var alertsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("重要位置实时检测预警")
                .font(.subheadline.bold())
                .foregroundColor(.white)

            ForEach(store.alerts) { ev in
                let borderCol: Color = ev.severity == "CRITICAL" ? .red : (ev.severity == "HIGH" ? .orange : .cyan)
                Text(ev.messageText)
                    .font(.caption)
                    .foregroundColor(.white)
                    .lineSpacing(3)
                    .padding(9)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(borderCol.opacity(0.14))
                    .cornerRadius(8)
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(borderCol.opacity(0.45)))
                    .onTapGesture {
                        UIPasteboard.general.string = ev.messageText
                    }
            }
        }
        .padding(14)
        .background(cardBg)
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.08)))
    }

    private func metricCell(_ title: String, _ value: String, _ color: Color) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption2).foregroundColor(.gray)
            Text(value).font(.system(size: 13, weight: .bold, design: .monospaced)).foregroundColor(color)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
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
            Text("请点击右上角齿轮图标填入 Supabase URL 和 Anon Key，并确保云端推演已至少运行一次。")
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
