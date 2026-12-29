import Foundation
import SwiftUI

struct ForecastPoint: Codable, Identifiable {
    var id: Int { step }
    let step: Int
    let close: Double
    let high: Double
    let low: Double
}

struct OptionStrategyRef: Codable {
    let name: String?
    let shortLeg: String?
    let longLeg: String?
    let netCredit: Double?
    let brief: String?

    enum CodingKeys: String, CodingKey {
        case name, brief
        case shortLeg = "short_leg"
        case longLeg = "long_leg"
        case netCredit = "net_credit"
    }
}

struct OptionsContext: Codable {
    let available: Bool?
    let source: String?
    let dte: Int?
    let pcrOi: Double?
    let callWall: Double?
    let callWallOi: Int?
    let putWall: Double?
    let putWallOi: Int?
    let maxPain: Double?
    let atmIv: Double?
    let skewLabel: String?
    let gammaTrigger: Double?
    let gammaRegime: String?
    let gammaRegimeLabel: String?
    let suggestedStrategy: OptionStrategyRef?

    enum CodingKeys: String, CodingKey {
        case available, source, dte
        case pcrOi = "pcr_oi"
        case callWall = "call_wall"
        case callWallOi = "call_wall_oi"
        case putWall = "put_wall"
        case putWallOi = "put_wall_oi"
        case maxPain = "max_pain"
        case atmIv = "atm_iv"
        case skewLabel = "skew_label"
        case gammaTrigger = "gamma_trigger"
        case gammaRegime = "gamma_regime"
        case gammaRegimeLabel = "gamma_regime_label"
        case suggestedStrategy = "suggested_strategy"
    }

    var isReady: Bool { available == true && (callWall ?? 0) > 0 }
}

struct PathForecast: Codable {
    let headline: String?
    let primaryProb: Int?
    let primaryPath: String?
    let altProb: Int?
    let altPath: String?
    let optionPlan: String?
    let regime: String?

    enum CodingKeys: String, CodingKey {
        case headline, regime
        case primaryProb = "primary_prob"
        case primaryPath = "primary_path"
        case altProb = "alt_prob"
        case altPath = "alt_path"
        case optionPlan = "option_plan"
    }

    var isReady: Bool { !(headline ?? "").isEmpty }
}

struct MarketContext: Codable {
    let available: Bool?
    let ruBrSpread: Double?
    let ruNrSpread: Double?
    let ruWarrantTons: Double?
    let ruWarrantChg: Double?
    let top20NetLong: Double?
    let top20NetLongChg: Double?
    let top20Bias: String?

    enum CodingKeys: String, CodingKey {
        case available
        case ruBrSpread = "ru_br_spread"
        case ruNrSpread = "ru_nr_spread"
        case ruWarrantTons = "ru_warrant_tons"
        case ruWarrantChg = "ru_warrant_chg"
        case top20NetLong = "top20_net_long"
        case top20NetLongChg = "top20_net_long_chg"
        case top20Bias = "top20_bias"
    }

    var isReady: Bool { available == true }
}

struct RUAlertEvent: Codable, Identifiable {
    let id: Int64
    let createdAt: String?
    let contract: String
    let eventType: String
    let severity: String
    let price: Double
    let triggerLevel: Double?
    let pathStatus: String
    let messageText: String

    enum CodingKeys: String, CodingKey {
        case id, contract, severity, price
        case createdAt = "created_at"
        case eventType = "event_type"
        case triggerLevel = "trigger_level"
        case pathStatus = "path_status"
        case messageText = "message_text"
    }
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

    let optionsContext: OptionsContext?
    let pathForecast: PathForecast?
    let marketContext: MarketContext?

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
        case optionsContext = "options_context"
        case pathForecast = "path_forecast"
        case marketContext = "market_context"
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
