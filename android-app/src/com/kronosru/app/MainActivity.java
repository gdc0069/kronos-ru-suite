package com.kronosru.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Kronos RU 天然橡胶主力看板（红米 K70 Android 14/15 HyperOS 原生轻量版）
 * 中国期货色彩惯例：红涨（做多 #EF4444） / 绿跌（做空 #10B981） / 琥珀（观望 #F59E0B）
 */
public class MainActivity extends Activity {
    private static final String PREFS = "kronos_ru_prefs";
    private static final String KEY_URL = "supabase_url";
    private static final String KEY_ANON = "supabase_anon";
    private static final String KEY_CACHE = "cached_signals_json";

    private static final int BG_DARK = Color.parseColor("#0B0F17");
    private static final int CARD_BG = Color.parseColor("#131A26");
    private static final int CARD_BORDER = Color.parseColor("#1F2937");
    private static final int TEXT_MAIN = Color.parseColor("#F8FAFC");
    private static final int TEXT_SUB = Color.parseColor("#94A3B8");
    private static final int COLOR_LONG = Color.parseColor("#EF4444");
    private static final int COLOR_SHORT = Color.parseColor("#10B981");
    private static final int COLOR_BOTH = Color.parseColor("#6366F1");
    private static final int COLOR_WAIT = Color.parseColor("#F59E0B");
    private static final int COLOR_ACCENT = Color.parseColor("#38BDF8");

    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    private List<SignalModel> signals = new ArrayList<>();
    private SignalModel activeSignal = null;

    // UI 控件引用
    private TextView statusText;
    private TextView contractText;
    private TextView metaTagText;
    private TextView priceText;
    private TextView directionBadge;
    private TextView kronosInfoText;

    private ForecastChartView chartView;
    private TextView summaryTextView;
    private LinearLayout tradeMetricsRow;
    private TextView entryLabelView;
    private TextView entryVal, slVal, tpVal, rrVal, resVal, supVal;
    private TextView riskTextView;
    private LinearLayout historyContainer;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        buildUi();
        loadCacheThenRefresh();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        executor.shutdownNow();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable roundedBox(int bgColor, int strokeColor, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(bgColor);
        d.setCornerRadius(dp(radiusDp));
        if (strokeColor != 0) {
            d.setStroke(dp(1), strokeColor);
        }
        return d;
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BG_DARK);

        // 适配红米 K70 状态栏 / 刘海屏安全区
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(0, insets.getSystemWindowInsetTop(), 0, insets.getSystemWindowInsetBottom());
            return insets;
        });

        // 顶部栏
        LinearLayout topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setPadding(dp(16), dp(12), dp(16), dp(10));

        LinearLayout titleCol = new LinearLayout(this);
        titleCol.setOrientation(LinearLayout.VERTICAL);
        titleCol.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView title = new TextView(this);
        title.setText("Kronos RU 加权 1H");
        title.setTextColor(TEXT_MAIN);
        title.setTextSize(18);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        titleCol.addView(title);

        statusText = new TextView(this);
        statusText.setText("等待连接 Supabase...");
        statusText.setTextColor(TEXT_SUB);
        statusText.setTextSize(11);
        titleCol.addView(statusText);
        topBar.addView(titleCol);

        Button btnRefresh = makeSmallButton("刷新", COLOR_ACCENT);
        btnRefresh.setOnClickListener(v -> fetchFromCloud());
        topBar.addView(btnRefresh);

        View spacer = new View(this);
        spacer.setLayoutParams(new LinearLayout.LayoutParams(dp(8), dp(1)));
        topBar.addView(spacer);

        Button btnSettings = makeSmallButton("设置", Color.parseColor("#475569"));
        btnSettings.setOnClickListener(v -> showSettingsDialog());
        topBar.addView(btnSettings);

        root.addView(topBar);

        // 滚动主体：上面图片，下面文字，底部历史
        ScrollView scroll = new ScrollView(this);
        scroll.setLayoutParams(new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(14), dp(4), dp(14), dp(24));

        // 1. 【上方：图片主卡】合约、现价、清晰定性大徽章 + Kronos 16H 走势预测图
        LinearLayout visualCard = makeCard();
        LinearLayout heroTop = new LinearLayout(this);
        heroTop.setOrientation(LinearLayout.HORIZONTAL);
        heroTop.setGravity(Gravity.CENTER_VERTICAL);

        contractText = new TextView(this);
        contractText.setText("KQ.i@SHFE.ru");
        contractText.setTextColor(TEXT_MAIN);
        contractText.setTextSize(15.5f);
        contractText.setTypeface(Typeface.DEFAULT_BOLD);
        contractText.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        heroTop.addView(contractText);

        metaTagText = new TextView(this);
        metaTagText.setText("1H · 未同步");
        metaTagText.setTextColor(TEXT_SUB);
        metaTagText.setTextSize(11);
        heroTop.addView(metaTagText);
        visualCard.addView(heroTop);

        LinearLayout heroMid = new LinearLayout(this);
        heroMid.setOrientation(LinearLayout.HORIZONTAL);
        heroMid.setGravity(Gravity.CENTER_VERTICAL);
        heroMid.setPadding(0, dp(8), 0, dp(6));

        priceText = new TextView(this);
        priceText.setText("--");
        priceText.setTextColor(TEXT_MAIN);
        priceText.setTextSize(30);
        priceText.setTypeface(Typeface.DEFAULT_BOLD);
        priceText.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        heroMid.addView(priceText);

        directionBadge = new TextView(this);
        directionBadge.setText("空仓观望");
        directionBadge.setTextColor(Color.WHITE);
        directionBadge.setTextSize(14.5f);
        directionBadge.setTypeface(Typeface.DEFAULT_BOLD);
        directionBadge.setPadding(dp(14), dp(7), dp(14), dp(7));
        directionBadge.setBackground(roundedBox(COLOR_WAIT, 0, 8));
        heroMid.addView(directionBadge);
        visualCard.addView(heroMid);

        kronosInfoText = new TextView(this);
        kronosInfoText.setText("Kronos 16H：等待数据");
        kronosInfoText.setTextColor(COLOR_ACCENT);
        kronosInfoText.setTextSize(12f);
        kronosInfoText.setPadding(0, 0, 0, dp(8));
        visualCard.addView(kronosInfoText);

        chartView = new ForecastChartView(this);
        chartView.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(220)));
        visualCard.addView(chartView);
        content.addView(visualCard);

        // 2. 【下方：文字结论与交易思路卡】
        LinearLayout briefCard = makeCard();
        LinearLayout briefHead = new LinearLayout(this);
        briefHead.setOrientation(LinearLayout.HORIZONTAL);
        briefHead.setGravity(Gravity.CENTER_VERTICAL);

        TextView briefTitle = new TextView(this);
        briefTitle.setText("交易结论与思路");
        briefTitle.setTextColor(TEXT_MAIN);
        briefTitle.setTextSize(14.5f);
        briefTitle.setTypeface(Typeface.DEFAULT_BOLD);
        briefTitle.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        briefHead.addView(briefTitle);

        Button copyBtn = makeSmallButton("复制", Color.parseColor("#334155"));
        copyBtn.setOnClickListener(v -> copySummary());
        briefHead.addView(copyBtn);
        briefCard.addView(briefHead);

        summaryTextView = new TextView(this);
        summaryTextView.setText("请在右上角“设置”中填入 Supabase URL 与 Anon Key 后刷新。");
        summaryTextView.setTextColor(TEXT_MAIN);
        summaryTextView.setTextSize(14);
        summaryTextView.setLineSpacing(dp(5), 1f);
        summaryTextView.setPadding(0, dp(10), 0, dp(12));
        briefCard.addView(summaryTextView);

        View divider = new View(this);
        divider.setBackgroundColor(CARD_BORDER);
        LinearLayout.LayoutParams divLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1));
        divLp.bottomMargin = dp(10);
        divider.setLayoutParams(divLp);
        briefCard.addView(divider);

        // 精简交易点位速览（仅展示有效结果点位）
        tradeMetricsRow = makeMetricRow();
        LinearLayout.LayoutParams row1Lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        row1Lp.bottomMargin = dp(10);
        tradeMetricsRow.setLayoutParams(row1Lp);
        entryVal = addMetricCellWithLabelRef(tradeMetricsRow, "入场区间", "--", true);
        slVal = addMetricCell(tradeMetricsRow, "止损位", "--");
        tpVal = addMetricCell(tradeMetricsRow, "止盈 T1 / T2", "--");
        briefCard.addView(tradeMetricsRow);

        LinearLayout levelRow = makeMetricRow();
        LinearLayout.LayoutParams row2Lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        row2Lp.bottomMargin = dp(10);
        levelRow.setLayoutParams(row2Lp);
        resVal = addMetricCell(levelRow, "阻力 R1 / R2", "--");
        supVal = addMetricCell(levelRow, "支撑 S1 / S2", "--");
        rrVal = addMetricCell(levelRow, "盈亏比", "--");
        briefCard.addView(levelRow);

        riskTextView = new TextView(this);
        riskTextView.setText("纪律：严控仓位，破止损无条件离场。");
        riskTextView.setTextColor(Color.parseColor("#FCA5A5"));
        riskTextView.setTextSize(12f);
        riskTextView.setPadding(dp(10), dp(8), dp(10), dp(8));
        riskTextView.setBackground(roundedBox(Color.parseColor("#2A1215"), Color.parseColor("#7F1D1D"), 8));
        briefCard.addView(riskTextView);
        content.addView(briefCard);

        // 3. 历史记录列表
        TextView histTitle = new TextView(this);
        histTitle.setText("历史推演记录（点击切换详情）");
        histTitle.setTextColor(TEXT_SUB);
        histTitle.setTextSize(12.5f);
        histTitle.setPadding(dp(4), dp(6), dp(4), dp(6));
        content.addView(histTitle);

        historyContainer = new LinearLayout(this);
        historyContainer.setOrientation(LinearLayout.VERTICAL);
        content.addView(historyContainer);

        scroll.addView(content);
        root.addView(scroll);
        setContentView(root);
    }

    private LinearLayout makeCard() {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setBackground(roundedBox(CARD_BG, CARD_BORDER, 12));
        card.setPadding(dp(14), dp(12), dp(14), dp(12));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.bottomMargin = dp(10);
        card.setLayoutParams(lp);
        return card;
    }

    private LinearLayout makeMetricRow() {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        return row;
    }

    private TextView addMetricCell(LinearLayout row, String label, String value) {
        return addMetricCellWithLabelRef(row, label, value, false);
    }

    private TextView addMetricCellWithLabelRef(LinearLayout row, String label, String value, boolean saveEntryLabel) {
        LinearLayout cell = new LinearLayout(this);
        cell.setOrientation(LinearLayout.VERTICAL);
        cell.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView lbl = new TextView(this);
        lbl.setText(label);
        lbl.setTextColor(TEXT_SUB);
        lbl.setTextSize(11);
        cell.addView(lbl);
        if (saveEntryLabel) {
            entryLabelView = lbl;
        }

        TextView val = new TextView(this);
        val.setText(value);
        val.setTextColor(TEXT_MAIN);
        val.setTextSize(13.5f);
        val.setTypeface(Typeface.DEFAULT_BOLD);
        val.setPadding(0, dp(3), 0, 0);
        cell.addView(val);

        row.addView(cell);
        return val;
    }

    private int stanceColor(SignalModel s) {
        String st = s.resolvedStance();
        if ("LONG".equals(st)) return COLOR_LONG;
        if ("SHORT".equals(st)) return COLOR_SHORT;
        if ("BOTH".equals(st)) return COLOR_BOTH;
        return COLOR_WAIT;
    }

    private Button makeSmallButton(String text, int bgColor) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextColor(Color.WHITE);
        b.setTextSize(12);
        b.setAllCaps(false);
        b.setMinHeight(0);
        b.setMinimumHeight(0);
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setPadding(dp(12), dp(6), dp(12), dp(6));
        b.setBackground(roundedBox(bgColor, 0, 8));
        return b;
    }

    private void loadCacheThenRefresh() {
        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        String cached = sp.getString(KEY_CACHE, "");
        if (!cached.isEmpty()) {
            try {
                signals = SignalModel.listFromJson(cached);
                if (!signals.isEmpty()) {
                    renderSignal(signals.get(0));
                    renderHistoryList();
                    statusText.setText("已加载离线缓存，正在同步...");
                }
            } catch (Exception ignored) {
            }
        }
        String url = sp.getString(KEY_URL, "");
        String anon = sp.getString(KEY_ANON, "");
        if (url.isEmpty() || anon.isEmpty()) {
            statusText.setText("未配置 Supabase，请点击右上角“设置”");
        } else {
            fetchFromCloud();
        }
    }

    private void fetchFromCloud() {
        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        String url = sp.getString(KEY_URL, "");
        String anon = sp.getString(KEY_ANON, "");
        if (url.isEmpty() || anon.isEmpty()) {
            showSettingsDialog();
            return;
        }
        statusText.setText("同步 Supabase 中...");
        executor.execute(() -> {
            try {
                String json = SupabaseClient.fetchRecentSignals(url, anon, 5);
                List<SignalModel> fetched = SignalModel.listFromJson(json);
                sp.edit().putString(KEY_CACHE, json).apply();
                mainHandler.post(() -> {
                    signals = fetched;
                    if (signals.isEmpty()) {
                        statusText.setText("连接成功，但 ru_signals 表暂无数据");
                    } else {
                        renderSignal(signals.get(0));
                        renderHistoryList();
                        statusText.setText("同步成功 · 共 " + signals.size() + " 条记录");
                    }
                });
            } catch (Exception e) {
                mainHandler.post(() -> {
                    statusText.setText("同步失败（可查看离线缓存）");
                    Toast.makeText(MainActivity.this, "拉取失败: " + e.getMessage(), Toast.LENGTH_LONG).show();
                });
            }
        });
    }

    private void renderSignal(SignalModel s) {
        activeSignal = s;
        String stance = s.resolvedStance();
        contractText.setText(s.contract);
        metaTagText.setText(s.timeframe + " · " + s.modeLabel() + " · " + s.barTime);
        priceText.setText(fmtInt(s.lastPrice));

        int dirColor = stanceColor(s);
        directionBadge.setText(s.directionLabel() + " " + s.confidence + "%");
        directionBadge.setBackground(roundedBox(dirColor, 0, 8));

        kronosInfoText.setText(String.format(
                Locale.CHINA,
                "Kronos 16H：%s → 目标 %s（区间 %s ~ %s）",
                s.kronosConsensus, fmtInt(s.kronosPredClose), fmtInt(s.kronosPredLow), fmtInt(s.kronosPredHigh)
        ));

        boolean showTradeRow = !"FLAT".equals(stance) && (s.entryLow > 0 || s.entryHigh > 0);
        tradeMetricsRow.setVisibility(showTradeRow ? View.VISIBLE : View.GONE);
        if (showTradeRow) {
            if (entryLabelView != null) {
                entryLabelView.setText("BOTH".equals(stance) && s.stopLoss <= 0 ? "震荡区间" : "入场区间");
            }
            entryVal.setText(fmtInt(s.entryLow) + "-" + fmtInt(s.entryHigh));
            slVal.setText(fmtInt(s.stopLoss));
            slVal.setTextColor(s.stopLoss > 0 ? COLOR_SHORT : TEXT_SUB);
            tpVal.setText(s.tp1 > 0 ? (fmtInt(s.tp1) + " / " + fmtInt(s.tp2)) : "--");
            tpVal.setTextColor(s.tp1 > 0 ? COLOR_LONG : TEXT_SUB);
        }

        resVal.setText(fmtInt(s.r1) + " / " + fmtInt(s.r2));
        supVal.setText(fmtInt(s.s1) + " / " + fmtInt(s.s2));
        rrVal.setText(s.rrRatio > 0 ? String.format(Locale.CHINA, "1 : %.2f", s.rrRatio) : "--");

        chartView.setSignal(s);
        summaryTextView.setText(s.summaryText);
        riskTextView.setText("纪律：" + s.riskNote);
    }

    private void renderHistoryList() {
        historyContainer.removeAllViews();
        for (SignalModel item : signals) {
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            row.setBackground(roundedBox(CARD_BG, CARD_BORDER, 10));
            row.setPadding(dp(12), dp(10), dp(12), dp(10));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.bottomMargin = dp(6);
            row.setLayoutParams(lp);

            TextView left = new TextView(this);
            left.setText(item.barTime + " · " + item.modeLabel());
            left.setTextColor(TEXT_SUB);
            left.setTextSize(12);
            left.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            row.addView(left);

            TextView mid = new TextView(this);
            mid.setText(fmtInt(item.lastPrice) + " → " + fmtInt(item.kronosPredClose));
            mid.setTextColor(TEXT_MAIN);
            mid.setTextSize(12.5f);
            mid.setPadding(0, 0, dp(10), 0);
            row.addView(mid);

            TextView tag = new TextView(this);
            tag.setText(item.directionLabel());
            tag.setTextColor(Color.WHITE);
            tag.setTextSize(11);
            tag.setPadding(dp(8), dp(3), dp(8), dp(3));
            tag.setBackground(roundedBox(stanceColor(item), 0, 6));
            row.addView(tag);

            row.setOnClickListener(v -> {
                renderSignal(item);
                Toast.makeText(MainActivity.this, "已切换至 " + item.barTime, Toast.LENGTH_SHORT).show();
            });
            historyContainer.addView(row);
        }
    }

    private void copySummary() {
        if (activeSignal == null || activeSignal.summaryText == null) return;
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        if (cm != null) {
            cm.setPrimaryClip(ClipData.newPlainText("RU战报", activeSignal.summaryText));
            Toast.makeText(this, "已复制战报到剪贴板", Toast.LENGTH_SHORT).show();
        }
    }

    private void showSettingsDialog() {
        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(dp(18), dp(12), dp(18), dp(6));

        EditText etUrl = new EditText(this);
        etUrl.setHint("Supabase URL (https://xxx.supabase.co)");
        etUrl.setText(sp.getString(KEY_URL, ""));
        etUrl.setSingleLine(true);
        layout.addView(etUrl);

        EditText etAnon = new EditText(this);
        etAnon.setHint("Supabase Anon Key（只读公钥）");
        etAnon.setText(sp.getString(KEY_ANON, ""));
        etAnon.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD);
        etAnon.setSingleLine(true);
        layout.addView(etAnon);

        new AlertDialog.Builder(this)
                .setTitle("Supabase 连接设置")
                .setView(layout)
                .setPositiveButton("保存并同步", (d, w) -> {
                    sp.edit()
                            .putString(KEY_URL, etUrl.getText().toString().trim())
                            .putString(KEY_ANON, etAnon.getText().toString().trim())
                            .apply();
                    fetchFromCloud();
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private String fmtInt(double v) {
        return v > 0 ? String.valueOf(Math.round(v)) : "--";
    }
}
