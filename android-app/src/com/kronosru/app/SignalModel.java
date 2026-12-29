package com.kronosru.app;

import org.json.JSONArray;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.List;

/**
 * RU 橡胶主力信号实体（零第三方依赖，直接映射 Supabase ru_signals 与 ru_alert_events 表）
 */
public class SignalModel {
    public long id;
    public String createdAt;
    public String barTime;
    public String contract;
    public String timeframe;
    public String mode;

    public String direction; // LONG / SHORT / BOTH / WAIT
    public int confidence;
    public double lastPrice;

    public double entryLow;
    public double entryHigh;
    public double stopLoss;
    public double tp1;
    public double tp2;
    public double rrRatio;

    public double r1;
    public double r2;
    public double s1;
    public double s2;

    public String donchianSignal;
    public double oiChange;
    public double oiChangePct;
    public double volRatio;
    public double macdHist;
    public double rsi14;

    public String kronosBias;
    public String kronosConsensus;
    public double kronosPredClose;
    public double kronosPredHigh;
    public double kronosPredLow;

    public String summaryText;
    public String riskNote;

    // 期权微结构（v2 新增，向后兼容旧记录）
    public boolean optAvailable;
    public int optDte;
    public double optCallWall;
    public int optCallWallOi;
    public double optPutWall;
    public int optPutWallOi;
    public double optMaxPain;
    public double optGammaTrigger;
    public double optPcrOi;
    public double optAtmIv;
    public String optSkewLabel = "";
    public String optGammaRegime = "";
    public String optGammaRegimeLabel = "";
    public String optStrategyName = "";
    public String optStrategyBrief = "";

    // 多维大概率路径推演（v2 新增）
    public String pathHeadline = "";
    public int primaryProb;
    public String primaryPath = "";
    public int altProb;
    public String altPath = "";
    public String optionPlan = "";

    // 四维现货/价差/仓单/席位快照（v2 新增）
    public boolean mktAvailable;
    public double ruBrSpread;
    public double ruNrSpread;
    public double ruWarrantTons;
    public double ruWarrantChg;
    public double top20NetLong;
    public double top20NetLongChg;
    public String top20Bias = "";

    public List<ForecastPoint> paths = new ArrayList<>();

    public static class ForecastPoint {
        public int step;
        public double close;
        public double high;
        public double low;
    }

    public static class AlertEvent {
        public long id;
        public String createdAt;
        public String contract;
        public String eventType;
        public String severity; // CRITICAL / HIGH / INFO
        public double price;
        public double triggerLevel;
        public String pathStatus;
        public String messageText;
    }

    public static SignalModel fromJson(JSONObject o) {
        SignalModel m = new SignalModel();
        m.id = o.optLong("id", 0);
        m.createdAt = o.optString("created_at", "");
        m.barTime = o.optString("bar_time", "-");
        m.contract = o.optString("contract", "SHFE.ru");
        m.timeframe = o.optString("timeframe", "1H");
        m.mode = o.optString("mode", "intraday");

        m.direction = o.optString("direction", "WAIT");
        m.confidence = o.optInt("confidence", 50);
        m.lastPrice = o.optDouble("last_price", 0);

        m.entryLow = o.optDouble("entry_low", 0);
        m.entryHigh = o.optDouble("entry_high", 0);
        m.stopLoss = o.optDouble("stop_loss", 0);
        m.tp1 = o.optDouble("tp1", 0);
        m.tp2 = o.optDouble("tp2", 0);
        m.rrRatio = o.optDouble("rr_ratio", 0);

        m.r1 = o.optDouble("r1", 0);
        m.r2 = o.optDouble("r2", 0);
        m.s1 = o.optDouble("s1", 0);
        m.s2 = o.optDouble("s2", 0);

        m.donchianSignal = o.optString("donchian_signal", "NONE");
        m.oiChange = o.optDouble("oi_change", 0);
        m.oiChangePct = o.optDouble("oi_change_pct", 0);
        m.volRatio = o.optDouble("vol_ratio", 0);
        m.macdHist = o.optDouble("macd_hist", 0);
        m.rsi14 = o.optDouble("rsi_14", 50);

        m.kronosBias = o.optString("kronos_bias", "NEUTRAL");
        m.kronosConsensus = o.optString("kronos_consensus", "-");
        m.kronosPredClose = o.optDouble("kronos_pred_close", m.lastPrice);
        m.kronosPredHigh = o.optDouble("kronos_pred_high", m.lastPrice);
        m.kronosPredLow = o.optDouble("kronos_pred_low", m.lastPrice);

        m.summaryText = o.optString("summary_text", "");
        m.riskNote = o.optString("risk_note", "");

        JSONObject opt = o.optJSONObject("options_context");
        if (opt != null && opt.optBoolean("available", false)) {
            m.optAvailable = true;
            m.optDte = opt.optInt("dte", 0);
            m.optCallWall = opt.optDouble("call_wall", 0);
            m.optCallWallOi = opt.optInt("call_wall_oi", 0);
            m.optPutWall = opt.optDouble("put_wall", 0);
            m.optPutWallOi = opt.optInt("put_wall_oi", 0);
            m.optMaxPain = opt.optDouble("max_pain", 0);
            m.optGammaTrigger = opt.optDouble("gamma_trigger", 0);
            m.optPcrOi = opt.optDouble("pcr_oi", 0);
            m.optAtmIv = opt.optDouble("atm_iv", 0);
            m.optSkewLabel = opt.optString("skew_label", "");
            m.optGammaRegime = opt.optString("gamma_regime", "");
            m.optGammaRegimeLabel = opt.optString("gamma_regime_label", "");
            JSONObject strat = opt.optJSONObject("suggested_strategy");
            if (strat != null) {
                m.optStrategyName = strat.optString("name", "");
                m.optStrategyBrief = strat.optString("brief", "");
            }
        }

        JSONObject pf = o.optJSONObject("path_forecast");
        if (pf != null) {
            m.pathHeadline = pf.optString("headline", "");
            m.primaryProb = pf.optInt("primary_prob", 0);
            m.primaryPath = pf.optString("primary_path", "");
            m.altProb = pf.optInt("alt_prob", 0);
            m.altPath = pf.optString("alt_path", "");
            m.optionPlan = pf.optString("option_plan", "");
        }

        JSONObject mkt = o.optJSONObject("market_context");
        if (mkt != null && mkt.optBoolean("available", false)) {
            m.mktAvailable = true;
            m.ruBrSpread = mkt.optDouble("ru_br_spread", Double.NaN);
            m.ruNrSpread = mkt.optDouble("ru_nr_spread", Double.NaN);
            m.ruWarrantTons = mkt.optDouble("ru_warrant_tons", Double.NaN);
            m.ruWarrantChg = mkt.optDouble("ru_warrant_chg", Double.NaN);
            m.top20NetLong = mkt.optDouble("top20_net_long", Double.NaN);
            m.top20NetLongChg = mkt.optDouble("top20_net_long_chg", Double.NaN);
            m.top20Bias = mkt.optString("top20_bias", "");
        }

        JSONArray arr = o.optJSONArray("kronos_paths");
        if (arr != null) {
            for (int i = 0; i < arr.length(); i++) {
                JSONObject p = arr.optJSONObject(i);
                if (p != null) {
                    ForecastPoint fp = new ForecastPoint();
                    fp.step = p.optInt("step", i + 1);
                    fp.close = p.optDouble("close", m.lastPrice);
                    fp.high = p.optDouble("high", fp.close);
                    fp.low = p.optDouble("low", fp.close);
                    m.paths.add(fp);
                }
            }
        }
        return m;
    }

    public static List<SignalModel> listFromJson(String jsonArrayStr) throws Exception {
        List<SignalModel> list = new ArrayList<>();
        JSONArray arr = new JSONArray(jsonArrayStr);
        for (int i = 0; i < arr.length(); i++) {
            JSONObject obj = arr.optJSONObject(i);
            if (obj != null) {
                list.add(fromJson(obj));
            }
        }
        return list;
    }

    public static List<AlertEvent> alertListFromJson(String jsonArrayStr) {
        List<AlertEvent> list = new ArrayList<>();
        if (jsonArrayStr == null || jsonArrayStr.trim().isEmpty()) return list;
        try {
            JSONArray arr = new JSONArray(jsonArrayStr);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) continue;
                AlertEvent e = new AlertEvent();
                e.id = o.optLong("id", 0);
                e.createdAt = o.optString("created_at", "");
                e.contract = o.optString("contract", "");
                e.eventType = o.optString("event_type", "");
                e.severity = o.optString("severity", "INFO");
                e.price = o.optDouble("price", 0);
                e.triggerLevel = o.optDouble("trigger_level", 0);
                e.pathStatus = o.optString("path_status", "");
                e.messageText = o.optString("message_text", "");
                list.add(e);
            }
        } catch (Exception ignored) {
        }
        return list;
    }

    public String resolvedStance() {
        if ("LONG".equals(direction)) return "LONG";
        if ("SHORT".equals(direction)) return "SHORT";
        if ("BOTH".equals(direction)) return "BOTH";
        if (summaryText != null && (summaryText.contains("多空均可") || summaryText.contains("高抛低吸"))) {
            return "BOTH";
        }
        return "FLAT";
    }

    public String directionLabel() {
        String st = resolvedStance();
        if ("LONG".equals(st)) return "做多";
        if ("SHORT".equals(st)) return "做空";
        if ("BOTH".equals(st)) return "多空均可";
        return "空仓观望";
    }

    public String modeLabel() {
        if ("review".equals(mode)) return "收盘复盘";
        if ("manual".equals(mode)) return "手动触发";
        return "盘中巡检";
    }
}
