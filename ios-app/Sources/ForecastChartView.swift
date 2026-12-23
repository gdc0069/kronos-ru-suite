import SwiftUI

struct ForecastChartView: View {
    let signal: RUSignal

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

            let allVals: [Double] = highs + lows + (
                (signal.direction == "LONG" || signal.direction == "SHORT")
                ? [signal.stopLoss, signal.tp1].compactMap { $0 }
                : []
            )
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

                // 止损/止盈参考虚线
                if signal.direction == "LONG" || signal.direction == "SHORT" {
                    if let sl = signal.stopLoss, sl > minV, sl < maxV {
                        let y = yPos(sl)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.green.opacity(0.8), style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
                    }
                    if let tp = signal.tp1, tp > minV, tp < maxV {
                        let y = yPos(tp)
                        Path { p in
                            p.move(to: CGPoint(x: padL, y: y))
                            p.addLine(to: CGPoint(x: w - padR, y: y))
                        }
                        .stroke(Color.red.opacity(0.8), style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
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
        .frame(height: 170)
    }
}
