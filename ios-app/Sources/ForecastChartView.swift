import SwiftUI

struct ForecastChartView: View {
    let signal: RUSignal

    private func isNearSpot(_ v: Double?) -> Double? {
        guard let val = v, val > 0, abs(val - signal.lastPrice) <= signal.lastPrice * 0.08 else {
            return nil
        }
        return val
    }

    var body: some View {
        GeometryReader { geo in
            let w = geo.size.width
            let h = geo.size.height
            let padL: CGFloat = 46
            let padR: CGFloat = 12
            let padT: CGFloat = 14
            let padB: CGFloat = 20
            let plotW = max(1, w - padL - padR)
            let plotH = max(1, h - padT - padB)

            let closes = [signal.lastPrice] + signal.kronosPaths.map(\.close)
            let highs = [signal.lastPrice] + signal.kronosPaths.map(\.high)
            let lows = [signal.lastPrice] + signal.kronosPaths.map(\.low)

            let isDirectional = (signal.resolvedStance == "LONG" || signal.resolvedStance == "SHORT")
            let refVals: [Double] = isDirectional
                ? [signal.stopLoss, signal.tp1].compactMap { ($0 ?? 0) > 0 ? $0 : nil }
                : [signal.r1, signal.s1].compactMap { ($0 ?? 0) > 0 ? $0 : nil }
            let optRefs: [Double] = (signal.optionsContext?.isReady == true)
                ? [isNearSpot(signal.optionsContext?.callWall), isNearSpot(signal.optionsContext?.maxPain)].compactMap { $0 }
                : []
            let allVals: [Double] = highs + lows + refVals + optRefs
            let rawMin = allVals.min() ?? signal.lastPrice - 100
            let rawMax = allVals.max() ?? signal.lastPrice + 100
            let span = max(rawMax - rawMin, 60)
            let minV = rawMin - span * 0.1
            let maxV = rawMax + span * 0.1
            let range = maxV - minV

            let n = closes.count
            let stepX = plotW / CGFloat(max(1, n - 1))

            let yPos: (Double) -> CGFloat = { value in
                padT + CGFloat((maxV - value) / range) * plotH
            }

            ZStack(alignment: .topLeading) {
                // 水平参考线与刻度
                ForEach(0..<4, id: \.self) { i in
                    let frac = Double(i) / 3.0
                    let y = padT + CGFloat(frac) * plotH
                    let priceVal = maxV - range * frac
                    Path { p in
                        p.move(to: CGPoint(x: padL, y: y))
                        p.addLine(to: CGPoint(x: w - padR, y: y))
                    }
                    .stroke(Color.white.opacity(0.08), lineWidth: 1)

                    Text("\(Int(priceVal.rounded()))")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundColor(.gray)
                        .position(x: 22, y: y)
                }

                // 预测高低区间阴影带
                if n > 1 {
                    Path { p in
                        for i in 0..<n {
                            let pt = CGPoint(x: padL + CGFloat(i) * stepX, y: yPos(highs[i]))
                            if i == 0 { p.move(to: pt) } else { p.addLine(to: pt) }
                        }
                        for i in (0..<n).reversed() {
                            p.addLine(to: CGPoint(x: padL + CGFloat(i) * stepX, y: yPos(lows[i])))
                        }
                        p.closeSubpath()
                    }
                    .fill(Color.cyan.opacity(0.18))
                }

                // 期权关键墙参考虚线（CW 紫线 / MP 金线）
                if let opt = signal.optionsContext, opt.isReady {
                    if let cw = opt.callWall, cw > minV, cw < maxV {
                        let y = yPos(cw)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.purple.opacity(0.85), style: StrokeStyle(lineWidth: 1.2, dash: [3, 3]))
                        Text("CW \(Int(cw.rounded()))")
                            .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                            .foregroundColor(.purple)
                            .position(x: padL + 30, y: max(padT + 7, y - 7))
                    }
                    if let mp = opt.maxPain, mp > minV, mp < maxV {
                        let y = yPos(mp)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.yellow.opacity(0.8), style: StrokeStyle(lineWidth: 1.1, dash: [3, 3]))
                        Text("MP \(Int(mp.rounded()))")
                            .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                            .foregroundColor(.yellow)
                            .position(x: padL + 30, y: min(h - padB - 7, y + 8))
                    }
                }

                // 止损/止盈 或 阻力/支撑 参考虚线
                if isDirectional {
                    if let sl = signal.stopLoss, sl > minV, sl < maxV {
                        let y = yPos(sl)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.green.opacity(0.8), style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
                        Text("SL \(Int(sl.rounded()))")
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundColor(.green)
                            .position(x: w - padR - 28, y: max(padT + 6, y - 8))
                    }
                    if let tp = signal.tp1, tp > minV, tp < maxV {
                        let y = yPos(tp)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.red.opacity(0.8), style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
                        Text("T1 \(Int(tp.rounded()))")
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundColor(.red)
                            .position(x: w - padR - 28, y: max(padT + 6, y - 8))
                    }
                } else {
                    if let r1 = signal.r1, r1 > minV, r1 < maxV {
                        let y = yPos(r1)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.red.opacity(0.75), style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
                        Text("R1 \(Int(r1.rounded()))")
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundColor(.red)
                            .position(x: w - padR - 28, y: max(padT + 6, y - 8))
                    }
                    if let s1 = signal.s1, s1 > minV, s1 < maxV {
                        let y = yPos(s1)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.green.opacity(0.75), style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
                        Text("S1 \(Int(s1.rounded()))")
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundColor(.green)
                            .position(x: w - padR - 28, y: max(padT + 6, y - 8))
                    }
                }

                // 预测中位折线
                if n > 1 {
                    let lineColor: Color = signal.kronosBias == "BULL" ? .red : (signal.kronosBias == "BEAR" ? .green : .cyan)
                    Path { p in
                        for i in 0..<n {
                            let pt = CGPoint(x: padL + CGFloat(i) * stepX, y: yPos(closes[i]))
                            if i == 0 { p.move(to: pt) } else { p.addLine(to: pt) }
                        }
                    }
                    .stroke(lineColor, lineWidth: 2.2)

                    let labelStride = max(1, (n - 1) / 4)
                    ForEach(0..<n, id: \.self) { i in
                        let x = padL + CGFloat(i) * stepX
                        let y = yPos(closes[i])
                        Circle()
                            .fill(Color.white)
                            .frame(width: (i == 0 || i == n - 1) ? 7 : 4, height: (i == 0 || i == n - 1) ? 7 : 4)
                            .position(x: x, y: y)

                        if i == n - 1 {
                            Text("\(Int(closes[i].rounded()))")
                                .font(.system(size: 10, weight: .bold, design: .monospaced))
                                .foregroundColor(.white)
                                .position(x: x - 18, y: max(padT + 8, y - 12))
                        }

                        if i == 0 || i == n - 1 || (i % labelStride == 0 && (n - 1 - i) >= labelStride / 2) {
                            Text(i == 0 ? "现" : "+\(i)H")
                                .font(.system(size: 10))
                                .foregroundColor(.gray)
                                .position(x: x, y: h - 8)
                        }
                    }
                }
            }
        }
        .frame(height: 225)
    }
}
