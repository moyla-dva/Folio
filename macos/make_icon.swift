import Cocoa
import CoreGraphics

func drawRoundedRect(_ ctx: CGContext, _ rect: CGRect, radius: CGFloat) -> CGPath {
    CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
}

func renderIcon(size: Int, to url: URL) throws {
    let s = CGFloat(size)
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    guard let ctx = CGContext(
        data: nil,
        width: size,
        height: size,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: colorSpace,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else {
        throw NSError(domain: "IconGen", code: 1)
    }
    ctx.setAllowsAntialiasing(true)
    ctx.setShouldAntialias(true)

    // 1. macOS Big Sur+ squircle base with subtle soft drop shadow
    let inset = s * 0.095
    let baseRect = CGRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
    let baseCorner = baseRect.width * 0.225
    let basePath = drawRoundedRect(ctx, baseRect, radius: baseCorner)

    ctx.saveGState()
    ctx.setShadow(
        offset: CGSize(width: 0, height: -s * 0.018),
        blur: s * 0.045,
        color: CGColor(red: 0.12, green: 0.11, blue: 0.09, alpha: 0.22)
    )
    ctx.addPath(basePath)
    ctx.setFillColor(CGColor(red: 0.96, green: 0.94, blue: 0.90, alpha: 1.0))
    ctx.fillPath()
    ctx.restoreGState()

    // Clip to squircle for layered stationery finish
    ctx.saveGState()
    ctx.addPath(basePath)
    ctx.clip()

    // Warm archival linen-to-cream vertical gradient (top light, bottom warm)
    let bgColors = [
        CGColor(red: 0.992, green: 0.985, blue: 0.965, alpha: 1.0), // #FDFBF6
        CGColor(red: 0.925, green: 0.900, blue: 0.848, alpha: 1.0), // #ECE6D8
    ] as CFArray
    if let grad = CGGradient(colorsSpace: colorSpace, colors: bgColors, locations: [0.0, 1.0]) {
        ctx.drawLinearGradient(
            grad,
            start: CGPoint(x: baseRect.midX, y: baseRect.maxY),
            end: CGPoint(x: baseRect.midX, y: baseRect.minY),
            options: []
        )
    }

    // 2. Elevated crisp inner stationery sheet (subtle paper-on-linen depth)
    let sheetInsetX = baseRect.width * 0.11
    let sheetInsetY = baseRect.height * 0.105
    let sheetRect = CGRect(
        x: baseRect.minX + sheetInsetX,
        y: baseRect.minY + sheetInsetY,
        width: baseRect.width - sheetInsetX * 2,
        height: baseRect.height - sheetInsetY * 2
    )
    let sheetCorner = sheetRect.width * 0.15
    let sheetPath = drawRoundedRect(ctx, sheetRect, radius: sheetCorner)

    ctx.saveGState()
    ctx.setShadow(
        offset: CGSize(width: 0, height: -s * 0.014),
        blur: s * 0.036,
        color: CGColor(red: 0.22, green: 0.19, blue: 0.14, alpha: 0.14)
    )
    ctx.addPath(sheetPath)
    ctx.setFillColor(CGColor(red: 1.0, green: 0.996, blue: 0.984, alpha: 1.0))
    ctx.fillPath()
    ctx.restoreGState()

    // Subtle crisp paper border
    ctx.addPath(sheetPath)
    ctx.setStrokeColor(CGColor(red: 0.18, green: 0.16, blue: 0.13, alpha: 0.07))
    ctx.setLineWidth(max(1.0, s * 0.004))
    ctx.strokePath()

    // 3. Botanical teal bookmark ribbon tucked cleanly at top-right of the sheet
    let ribW = sheetRect.width * 0.125
    let ribH = sheetRect.height * 0.21
    let ribX = sheetRect.maxX - sheetRect.width * 0.21
    let ribTop = sheetRect.maxY + s * 0.004
    let ribBot = ribTop - ribH
    let notchY = ribBot + ribW * 0.38

    let ribbonPath = CGMutablePath()
    ribbonPath.move(to: CGPoint(x: ribX, y: ribTop))
    ribbonPath.addLine(to: CGPoint(x: ribX + ribW, y: ribTop))
    ribbonPath.addLine(to: CGPoint(x: ribX + ribW, y: ribBot))
    ribbonPath.addLine(to: CGPoint(x: ribX + ribW * 0.5, y: notchY))
    ribbonPath.addLine(to: CGPoint(x: ribX, y: ribBot))
    ribbonPath.closeSubpath()

    ctx.saveGState()
    ctx.addPath(sheetPath)
    ctx.clip()
    ctx.setShadow(
        offset: CGSize(width: 0, height: -s * 0.008),
        blur: s * 0.018,
        color: CGColor(red: 0.08, green: 0.28, blue: 0.23, alpha: 0.24)
    )
    ctx.addPath(ribbonPath)
    ctx.setFillColor(CGColor(red: 0.110, green: 0.420, blue: 0.357, alpha: 1.0)) // #1C6B5B
    ctx.fillPath()
    ctx.restoreGState()

    // 4. Core Emblem: Sound Wave (left) morphing cleanly into Written Text Lines (right)
    let centerY = sheetRect.midY - sheetRect.height * 0.035

    // Left: 3 refined vertical acoustic waveform pills in botanical teal gradient
    let waveHeights: [CGFloat] = [0.21, 0.38, 0.26]
    let barW = sheetRect.width * 0.068
    let barGap = sheetRect.width * 0.044
    let waveStartX = sheetRect.minX + sheetRect.width * 0.145

    let tealColors = [
        CGColor(red: 0.165, green: 0.555, blue: 0.475, alpha: 1.0),
        CGColor(red: 0.095, green: 0.375, blue: 0.318, alpha: 1.0),
    ] as CFArray
    let tealGrad = CGGradient(colorsSpace: colorSpace, colors: tealColors, locations: [0.0, 1.0])

    for (idx, hRatio) in waveHeights.enumerated() {
        let bh = sheetRect.height * hRatio
        let bx = waveStartX + CGFloat(idx) * (barW + barGap)
        let by = centerY - bh / 2.0
        let barRect = CGRect(x: bx, y: by, width: barW, height: bh)
        let barPath = drawRoundedRect(ctx, barRect, radius: barW / 2.0)

        ctx.saveGState()
        ctx.addPath(barPath)
        ctx.clip()
        if let g = tealGrad {
            ctx.drawLinearGradient(
                g,
                start: CGPoint(x: barRect.midX, y: barRect.maxY),
                end: CGPoint(x: barRect.midX, y: barRect.minY),
                options: []
            )
        }
        ctx.restoreGState()
    }

    // Right: 3 editorial ink text lines aligned harmoniously with the waveform block
    let textStartX = waveStartX + CGFloat(waveHeights.count) * (barW + barGap) + sheetRect.width * 0.045
    let maxTextW = sheetRect.maxX - sheetRect.width * 0.145 - textStartX
    let lineH = max(2.0, sheetRect.height * 0.062)
    let lineGap = sheetRect.height * 0.096

    let lineSpecs: [(CGFloat, CGColor)] = [
        (1.00, CGColor(red: 0.145, green: 0.140, blue: 0.128, alpha: 0.90)), // top warm ink
        (0.82, CGColor(red: 0.290, green: 0.278, blue: 0.255, alpha: 0.72)), // mid ink
        (0.60, CGColor(red: 0.480, green: 0.460, blue: 0.425, alpha: 0.50)), // soft ink
    ]

    let topLineY = centerY + lineGap - lineH / 2.0
    for (idx, spec) in lineSpecs.enumerated() {
        let w = maxTextW * spec.0
        let y = topLineY - CGFloat(idx) * lineGap
        let lineRect = CGRect(x: textStartX, y: y, width: w, height: lineH)
        ctx.addPath(drawRoundedRect(ctx, lineRect, radius: lineH / 2.0))
        ctx.setFillColor(spec.1)
        ctx.fillPath()
    }

    // Outer crisp highlight rim inside squircle
    ctx.addPath(basePath)
    ctx.setStrokeColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.7))
    ctx.setLineWidth(max(1.0, s * 0.008))
    ctx.strokePath()

    ctx.restoreGState()

    guard let cgImg = ctx.makeImage() else {
        throw NSError(domain: "IconGen", code: 2)
    }
    let rep = NSBitmapImageRep(cgImage: cgImg)
    guard let png = rep.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "IconGen", code: 3)
    }
    try png.write(to: url)
}

guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: make_icon <output.iconset> [preview.png]\n", stderr)
    exit(1)
}
let iconsetDir = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: iconsetDir, withIntermediateDirectories: true)

let specs: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for (name, px) in specs {
    try renderIcon(size: px, to: iconsetDir.appendingPathComponent(name))
}

if CommandLine.arguments.count >= 3 {
    try renderIcon(size: 512, to: URL(fileURLWithPath: CommandLine.arguments[2]))
}
