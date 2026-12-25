package com.kronosru.app;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.graphics.Path;
import android.view.View;
import java.util.ArrayList;
import java.util.List;

/**
 * 原生 Canvas 绘制 Kronos 未来 K 线推演轨迹（含预测区间带、现价、止损/止盈参考线）
 */
public class ForecastChartView extends View {
    private SignalModel signal;

    private final Paint gridPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint bandPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint linePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint dotPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint slPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint tpPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint textPaint = new Paint(Paint.ANTI_ALIAS_FLAG);

    public ForecastChartView(Context context) {
        super(context);
        float d = context.getResources().getDisplayMetrics().density;

        gridPaint.setColor(Color.parseColor("#1E293B"));
        gridPaint.setStrokeWidth(1f * d);

        bandPaint.setColor(Color.parseColor("#3338BDF8"));
        bandPaint.setStyle(Paint.Style.FILL);

        linePaint.setColor(Color.parseColor("#38BDF8"));
        linePaint.setStrokeWidth(2.5f * d);
        linePaint.setStyle(Paint.Style.STROKE);

        dotPaint.setColor(Color.parseColor("#F8FAFC"));
        dotPaint.setStyle(Paint.Style.FILL);

        slPaint.setColor(Color.parseColor("#10B981"));
        slPaint.setStrokeWidth(1.2f * d);
        slPaint.setPathEffect(new DashPathEffect(new float[]{8f * d, 6f * d}, 0));

        tpPaint.setColor(Color.parseColor("#EF4444"));
        tpPaint.setStrokeWidth(1.2f * d);
        tpPaint.setPathEffect(new DashPathEffect(new float[]{8f * d, 6f * d}, 0));

        textPaint.setColor(Color.parseColor("#94A3B8"));
        textPaint.setTextSize(10.5f * d);
    }

    public void setSignal(SignalModel signal) {
        this.signal = signal;
        invalidate();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        float w = getWidth();
        float h = getHeight();
        float d = getResources().getDisplayMetrics().density;

        if (signal == null || signal.paths == null || signal.paths.isEmpty()) {
            canvas.drawText("暂无 Kronos 推演轨迹数据", 16f * d, h / 2f, textPaint);
            return;
        }

        float padL = 54f * d;
        float padR = 16f * d;
        float padT = 18f * d;
        float padB = 24f * d;
        float plotW = Math.max(1f, w - padL - padR);
        float plotH = Math.max(1f, h - padT - padB);

        List<Double> closes = new ArrayList<>();
        List<Double> highs = new ArrayList<>();
        List<Double> lows = new ArrayList<>();
        closes.add(signal.lastPrice);
        highs.add(signal.lastPrice);
        lows.add(signal.lastPrice);

        double minV = signal.lastPrice;
        double maxV = signal.lastPrice;
        for (SignalModel.ForecastPoint fp : signal.paths) {
            closes.add(fp.close);
            highs.add(fp.high);
            lows.add(fp.low);
            minV = Math.min(minV, fp.low);
            maxV = Math.max(maxV, fp.high);
        }
        String stance = signal.resolvedStance();
        boolean isDirectional = "LONG".equals(stance) || "SHORT".equals(stance);
        if (isDirectional) {
            if (signal.stopLoss > 0) {
                minV = Math.min(minV, signal.stopLoss);
                maxV = Math.max(maxV, signal.stopLoss);
            }
            if (signal.tp1 > 0) {
                minV = Math.min(minV, signal.tp1);
                maxV = Math.max(maxV, signal.tp1);
            }
        } else {
            if (signal.r1 > 0) {
                minV = Math.min(minV, signal.r1);
                maxV = Math.max(maxV, signal.r1);
            }
            if (signal.s1 > 0) {
                minV = Math.min(minV, signal.s1);
                maxV = Math.max(maxV, signal.s1);
            }
        }

        double span = Math.max(maxV - minV, 60.0);
        minV -= span * 0.1;
        maxV += span * 0.1;
        final double fMin = minV;
        final double fSpan = maxV - minV;

        // 水平网格与价格刻度
        for (int i = 0; i <= 3; i++) {
            float y = padT + plotH * (i / 3f);
            canvas.drawLine(padL, y, w - padR, y, gridPaint);
            double v = maxV - fSpan * (i / 3.0);
            canvas.drawText(String.valueOf(Math.round(v)), 4f * d, y + 4f * d, textPaint);
        }

        int n = closes.size();
        float stepX = plotW / Math.max(1, n - 1);

        // 预测高低区间阴影带
        Path bandPath = new Path();
        for (int i = 0; i < n; i++) {
            float x = padL + i * stepX;
            float y = padT + (float) ((maxV - highs.get(i)) / fSpan * plotH);
            if (i == 0) bandPath.moveTo(x, y); else bandPath.lineTo(x, y);
        }
        for (int i = n - 1; i >= 0; i--) {
            float x = padL + i * stepX;
            float y = padT + (float) ((maxV - lows.get(i)) / fSpan * plotH);
            bandPath.lineTo(x, y);
        }
        bandPath.close();
        canvas.drawPath(bandPath, bandPaint);

        // 止损/止盈或阻力/支撑虚线参考
        if (isDirectional) {
            if (signal.stopLoss > fMin && signal.stopLoss < maxV) {
                float ySl = padT + (float) ((maxV - signal.stopLoss) / fSpan * plotH);
                canvas.drawLine(padL, ySl, w - padR, ySl, slPaint);
                canvas.drawText("SL " + Math.round(signal.stopLoss), w - padR - 60f * d, ySl - 3f * d, textPaint);
            }
            if (signal.tp1 > fMin && signal.tp1 < maxV) {
                float yTp = padT + (float) ((maxV - signal.tp1) / fSpan * plotH);
                canvas.drawLine(padL, yTp, w - padR, yTp, tpPaint);
                canvas.drawText("T1 " + Math.round(signal.tp1), w - padR - 60f * d, yTp - 3f * d, textPaint);
            }
        } else {
            if (signal.r1 > fMin && signal.r1 < maxV) {
                float yR1 = padT + (float) ((maxV - signal.r1) / fSpan * plotH);
                canvas.drawLine(padL, yR1, w - padR, yR1, tpPaint);
                canvas.drawText("R1 " + Math.round(signal.r1), w - padR - 60f * d, yR1 - 3f * d, textPaint);
            }
            if (signal.s1 > fMin && signal.s1 < maxV) {
                float yS1 = padT + (float) ((maxV - signal.s1) / fSpan * plotH);
                canvas.drawLine(padL, yS1, w - padR, yS1, slPaint);
                canvas.drawText("S1 " + Math.round(signal.s1), w - padR - 60f * d, yS1 - 3f * d, textPaint);
            }
        }

        // 预测中位折线（按中国期货习惯：涨红跌绿）
        if ("BULL".equals(signal.kronosBias)) {
            linePaint.setColor(Color.parseColor("#EF4444"));
        } else if ("BEAR".equals(signal.kronosBias)) {
            linePaint.setColor(Color.parseColor("#10B981"));
        } else {
            linePaint.setColor(Color.parseColor("#38BDF8"));
        }

        Path curve = new Path();
        for (int i = 0; i < n; i++) {
            float x = padL + i * stepX;
            float y = padT + (float) ((maxV - closes.get(i)) / fSpan * plotH);
            if (i == 0) curve.moveTo(x, y); else curve.lineTo(x, y);
        }
        canvas.drawPath(curve, linePaint);

        // 节点与底部步数标签（自适应步长，兼容 8H / 16H 预测轨不重叠）
        int labelStride = Math.max(1, (n - 1) / 4);
        for (int i = 0; i < n; i++) {
            float x = padL + i * stepX;
            float y = padT + (float) ((maxV - closes.get(i)) / fSpan * plotH);
            canvas.drawCircle(x, y, (i == 0 || i == n - 1) ? 3.8f * d : 2f * d, dotPaint);
            if (i == n - 1) {
                canvas.drawText(String.valueOf(Math.round(closes.get(i))), x - 34f * d, Math.max(padT + 10f * d, y - 6f * d), textPaint);
            }
            if (i == 0 || i == n - 1 || (i % labelStride == 0 && (n - 1 - i) >= labelStride / 2)) {
                String lbl = (i == 0) ? "现" : ("+" + i + "H");
                canvas.drawText(lbl, x - 11f * d, h - 6f * d, textPaint);
            }
        }
    }
}
