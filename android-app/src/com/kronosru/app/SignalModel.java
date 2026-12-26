package com.kronosru.app;

import org.json.JSONArray;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.List;

/**
 * RU 橡胶主力信号实体（零第三方依赖，直接映射 Supabase ru_signals 表）
 */
public class SignalModel {
    public long id;
    public String createdAt;
    public String barTime;
    public String contract;
    public String timeframe;
    public String mode;

    public String direction; // LONG / SHORT / WAIT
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

    public List<ForecastPoint> paths = new ArrayList<>();

    public static class ForecastPoint {
        public int step;
        public double close;
        public double high;
        public double low;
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
