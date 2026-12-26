import Foundation
import SwiftUI

struct ForecastPoint: Codable, Identifiable {
    var id: Int { step }
    let step: Int
    let close: Double
    let high: Double
    let low: Double
}

struct RUSignal: Codable, Identifiable {
    let id: Int64
    let createdAt: String?
    let barTime: String
    let contract: String
    let timeframe: String
    let mode: String

    let direction: String
    let confidence: Int
    let lastPrice: Double

    let entryLow: Double?
    let entryHigh: Double?
    let stopLoss: Double?
    let tp1: Double?
    let tp2: Double?
    let rrRatio: Double?

    let r1: Double?
    let r2: Double?
    let s1: Double?
    let s2: Double?

    let donchianSignal: String
    let oiChange: Double?
    let oiChangePct: Double?
    let volRatio: Double?
    let macdHist: Double?
    let rsi14: Double?

    let kronosBias: String
    let kronosConsensus: String
    let kronosPredClose: Double?
    let kronosPredHigh: Double?
    let kronosPredLow: Double?
    let kronosPaths: [ForecastPoint]

    let summaryText: String
    let riskNote: String

    enum CodingKeys: String, CodingKey {
        case id
        case createdAt = "created_at"
        case barTime = "bar_time"
        case contract, timeframe, mode, direction, confidence
        case lastPrice = "last_price"
        case entryLow = "entry_low"
        case entryHigh = "entry_high"
        case stopLoss = "stop_loss"
        case tp1, tp2
        case rrRatio = "rr_ratio"
        case r1, r2, s1, s2
        case donchianSignal = "donchian_signal"
        case oiChange = "oi_change"
        case oiChangePct = "oi_change_pct"
        case volRatio = "vol_ratio"
        case macdHist = "macd_hist"
        case rsi14 = "rsi_14"
        case kronosBias = "kronos_bias"
        case kronosConsensus = "kronos_consensus"
        case kronosPredClose = "kronos_pred_close"
        case kronosPredHigh = "kronos_pred_high"
        case kronosPredLow = "kronos_pred_low"
        case kronosPaths = "kronos_paths"
        case summaryText = "summary_text"
        case riskNote = "risk_note"
    }

    var resolvedStance: String {
        if direction == "LONG" { return "LONG" }
        if direction == "SHORT" { return "SHORT" }
        if direction == "BOTH" { return "BOTH" }
        if summaryText.contains("多空均可") || summaryText.contains("高抛低吸") {
            return "BOTH"
        }
        return "FLAT"
    }

    var directionLabel: String {
        switch resolvedStance {
        case "LONG": return "做多"
        case "SHORT": return "做空"
        case "BOTH": return "多空均可"
        default: return "空仓观望"
        }
    }

    /// 中国期货色彩惯例：红涨（做多） / 绿跌（做空） / 紫蓝（多空均可） / 琥珀（空仓观望）
    var directionColor: Color {
        switch resolvedStance {
        case "LONG": return Color(red: 0.937, green: 0.267, blue: 0.267)
        case "SHORT": return Color(red: 0.063, green: 0.725, blue: 0.506)
        case "BOTH": return Color(red: 0.388, green: 0.400, blue: 0.945)
        default: return Color(red: 0.961, green: 0.620, blue: 0.043)
        }
    }

    var modeLabel: String {
        switch mode {
        case "review": return "收盘复盘"
        case "manual": return "手动触发"
        default: return "盘中巡检"
        }
    }
}
