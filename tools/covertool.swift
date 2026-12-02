// covertool — album-cover cleanup for the Media Archive, using only macOS frameworks
// (Vision for finding the sleeve, Core Image for straightening and colour).
//
//   covertool detect <in>                         -> JSON: the sleeve's corners (0..1, top-left origin)
//   covertool auto   <in> <out.jpg> [opts]        -> find sleeve, straighten, crop, auto-enhance
//   covertool manual <in> <out.jpg> --corners tlx,tly,trx,try,brx,bry,blx,bly [opts]
//
// opts: --size N (longest side, default 1200)  --square auto|yes|no (default auto)
//       --enhance yes|no (default yes in auto, no in manual)  --inset F (trim each edge, default 0.01)
//       --exposure EV  --brightness -1..1  --contrast 0..4 (1 = none)  --saturation 0..4 (1 = none)
//       --warmth -1..1  --rotate 0|90|180|270  --quality 0..1 (default 0.92)
// advanced: --highlights 0..1 (1 = none)  --shadows -1..1 (0 = none)  --blackpoint 0..0.5  --whitepoint 0.5..1
//           --temp K (light the photo was taken under, 6500 = none; overrides --warmth)  --tint -100..100
// Never writes over the input file. Prints a one-line JSON result.
import Foundation
import CoreImage
import CoreImage.CIFilterBuiltins
import Vision
import ImageIO
import UniformTypeIdentifiers

struct Fail: Error { let msg: String }

func out(_ d: [String: Any]) {
    let j = try! JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])
    print(String(data: j, encoding: .utf8)!)
}

func load(_ path: String) throws -> CIImage {
    guard let img = CIImage(contentsOf: URL(fileURLWithPath: path), options: [.applyOrientationProperty: true]) else {
        throw Fail(msg: "cannot read image: \(path)")
    }
    // normalise the origin to (0,0)
    return img.transformed(by: CGAffineTransform(translationX: -img.extent.origin.x, y: -img.extent.origin.y))
}

/// Corners in Core Image space (pixels, bottom-left origin): tl, tr, br, bl
typealias Quad = (tl: CGPoint, tr: CGPoint, br: CGPoint, bl: CGPoint)

func detect(_ img: CIImage) throws -> (Quad, Float)? {
    let req = VNDetectRectanglesRequest()
    req.minimumAspectRatio = 0.3
    req.maximumAspectRatio = 1.0
    req.minimumSize = 0.2
    req.quadratureTolerance = 30
    req.minimumConfidence = 0.4
    req.maximumObservations = 8
    try VNImageRequestHandler(ciImage: img, options: [:]).perform([req])
    guard let obs = req.results, !obs.isEmpty else { return nil }
    // the sleeve is the largest confident rectangle
    func area(_ o: VNRectangleObservation) -> CGFloat { o.boundingBox.width * o.boundingBox.height }
    let best = obs.max { area($0) * CGFloat($0.confidence) < area($1) * CGFloat($1.confidence) }!
    let w = img.extent.width, h = img.extent.height
    func px(_ p: CGPoint) -> CGPoint { CGPoint(x: p.x * w, y: p.y * h) }   // Vision: normalised, bottom-left
    return ((px(best.topLeft), px(best.topRight), px(best.bottomRight), px(best.bottomLeft)), best.confidence)
}

func dist(_ a: CGPoint, _ b: CGPoint) -> CGFloat { hypot(a.x - b.x, a.y - b.y) }

func straighten(_ img: CIImage, _ q: Quad, square: String, inset: CGFloat) -> CIImage {
    let f = CIFilter.perspectiveCorrection()
    f.inputImage = img
    f.topLeft = q.tl; f.topRight = q.tr; f.bottomRight = q.br; f.bottomLeft = q.bl
    var r = f.outputImage!
    r = r.transformed(by: CGAffineTransform(translationX: -r.extent.origin.x, y: -r.extent.origin.y))
    // true aspect from the quad's side lengths (perspective correction output can be off for steep angles)
    let qw = (dist(q.tl, q.tr) + dist(q.bl, q.br)) / 2, qh = (dist(q.tl, q.bl) + dist(q.tr, q.br)) / 2
    var tw = r.extent.width, th = r.extent.width * qh / qw
    if square == "yes" || (square == "auto" && abs(qw / qh - 1) < 0.15) { th = tw }   // CD sleeves are square
    r = r.transformed(by: CGAffineTransform(scaleX: 1, y: th / r.extent.height))
    if inset > 0 {   // trim a hair off each edge: removes table/shadow fringe left by detection
        let dx = tw * inset, dy = th * inset
        r = r.cropped(to: CGRect(x: dx, y: dy, width: tw - 2 * dx, height: th - 2 * dy))
        r = r.transformed(by: CGAffineTransform(translationX: -dx, y: -dy))
        tw -= 2 * dx; th -= 2 * dy
    }
    return r
}

func adjust(_ img: CIImage, _ o: [String: String]) -> CIImage {
    var r = img
    if o["enhance"] == "yes" {
        for f in r.autoAdjustmentFilters(options: [.redEye: false]) {
            f.setValue(r, forKey: kCIInputImageKey); r = f.outputImage ?? r
        }
    }
    if let ev = Float(o["exposure"] ?? "") {
        let f = CIFilter.exposureAdjust(); f.inputImage = r; f.ev = ev; r = f.outputImage!
    }
    let b = Float(o["brightness"] ?? "0") ?? 0, c = Float(o["contrast"] ?? "1") ?? 1, s = Float(o["saturation"] ?? "1") ?? 1
    if b != 0 || c != 1 || s != 1 {
        let f = CIFilter.colorControls(); f.inputImage = r; f.brightness = b; f.contrast = c; f.saturation = s; r = f.outputImage!
    }
    // highlights 0..1 (1 = none; lower recovers blown highlights), shadows -1..1 (0 = none; up lifts shadows)
    let hi = Float(o["highlights"] ?? "1") ?? 1, sh = Float(o["shadows"] ?? "0") ?? 0
    if hi != 1 || sh != 0 {
        let f = CIFilter.highlightShadowAdjust(); f.inputImage = r
        f.highlightAmount = hi; f.shadowAmount = sh; f.radius = 0
        r = f.outputImage!
    }
    // black point 0..0.5 / white point 0.5..1: levels via a tone curve
    let bp = CGFloat(Double(o["blackpoint"] ?? "0") ?? 0), wp = CGFloat(Double(o["whitepoint"] ?? "1") ?? 1)
    if bp != 0 || wp != 1 {
        let f = CIFilter.toneCurve(); f.inputImage = r
        func lv(_ x: CGFloat) -> CGFloat { min(1, max(0, (x - bp) / max(0.01, wp - bp))) }
        f.point0 = CGPoint(x: 0, y: 0); f.point1 = CGPoint(x: 0.25, y: lv(0.25)); f.point2 = CGPoint(x: 0.5, y: lv(0.5))
        f.point3 = CGPoint(x: 0.75, y: lv(0.75)); f.point4 = CGPoint(x: 1, y: lv(1))
        r = f.outputImage!
    }
    // colour temperature: --warmth -1..1 (simple) or --temp K (photo was lit at K; 6500 = none) plus --tint -100..100
    var temp: CGFloat = 6500
    if let w = Double(o["warmth"] ?? "") { temp = CGFloat(6500 + 1500 * w) }   // higher neutral -> warmer result
    if let k = Double(o["temp"] ?? "") { temp = CGFloat(k) }
    let tint = CGFloat(Double(o["tint"] ?? "0") ?? 0)
    if temp != 6500 || tint != 0 {
        let f = CIFilter.temperatureAndTint(); f.inputImage = r
        f.neutral = CIVector(x: temp, y: tint); f.targetNeutral = CIVector(x: 6500, y: 0)
        r = f.outputImage!
    }
    if let rot = Int(o["rotate"] ?? "0"), rot % 360 != 0 {
        r = r.transformed(by: CGAffineTransform(rotationAngle: -CGFloat(rot) * .pi / 180))
        r = r.transformed(by: CGAffineTransform(translationX: -r.extent.origin.x, y: -r.extent.origin.y))
    }
    return r
}

func save(_ img: CIImage, _ path: String, size: CGFloat, quality: CGFloat, input: String) throws -> (Int, Int) {
    if URL(fileURLWithPath: path).standardizedFileURL == URL(fileURLWithPath: input).standardizedFileURL {
        throw Fail(msg: "refusing to overwrite the input photo")
    }
    let scale = min(1, size / max(img.extent.width, img.extent.height))
    let r = img.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    let ctx = CIContext()
    let cs = CGColorSpace(name: CGColorSpace.sRGB)!
    try ctx.writeJPEGRepresentation(of: r, to: URL(fileURLWithPath: path), colorSpace: cs,
                                    options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: quality])
    return (Int(r.extent.width.rounded()), Int(r.extent.height.rounded()))
}

func parse(_ args: ArraySlice<String>) -> [String: String] {
    var o: [String: String] = [:]; var it = args.makeIterator()
    while let a = it.next() { if a.hasPrefix("--") { o[String(a.dropFirst(2))] = it.next() ?? "" } }
    return o
}

let argv = CommandLine.arguments
do {
    guard argv.count >= 3 else { throw Fail(msg: "usage: covertool detect|auto|manual <in> [<out.jpg>] [options]") }
    let mode = argv[1], input = argv[2]
    let img = try load(input)
    let W = img.extent.width, H = img.extent.height
    func norm(_ p: CGPoint) -> [Double] { [Double(p.x / W), Double(1 - p.y / H)] }   // to top-left origin
    switch mode {
    case "detect":
        if let (q, conf) = try detect(img) {
            out(["ok": true, "found": true, "confidence": conf, "width": Int(W), "height": Int(H),
                 "corners": ["tl": norm(q.tl), "tr": norm(q.tr), "br": norm(q.br), "bl": norm(q.bl)]])
        } else {
            out(["ok": true, "found": false, "width": Int(W), "height": Int(H)])
        }
    case "auto", "manual":
        guard argv.count >= 4 else { throw Fail(msg: "missing output path") }
        let output = argv[3]
        var o = parse(argv.dropFirst(4))
        var q: Quad, how: String, conf: Float = 1
        if mode == "manual" {
            let v = (o["corners"] ?? "").split(separator: ",").compactMap { Double($0) }
            guard v.count == 8 else { throw Fail(msg: "--corners needs 8 numbers: tlx,tly,trx,try,brx,bry,blx,bly (0..1, top-left origin)") }
            func px(_ x: Double, _ y: Double) -> CGPoint { CGPoint(x: CGFloat(x) * W, y: (1 - CGFloat(y)) * H) }
            q = (px(v[0], v[1]), px(v[2], v[3]), px(v[4], v[5]), px(v[6], v[7])); how = "manual"
            if o["enhance"] == nil { o["enhance"] = "no" }
        } else {
            if o["enhance"] == nil { o["enhance"] = "yes" }
            if let (dq, c) = try detect(img) { q = dq; conf = c; how = "detected" }
            else { q = (CGPoint(x: 0, y: H), CGPoint(x: W, y: H), CGPoint(x: W, y: 0), CGPoint(x: 0, y: 0)); how = "whole photo (no sleeve found)" }
        }
        let inset = CGFloat(Double(o["inset"] ?? "") ?? (how == "detected" ? 0.01 : 0))
        var r = straighten(img, q, square: o["square"] ?? "auto", inset: inset)
        r = adjust(r, o)
        let (w, h) = try save(r, output, size: CGFloat(Double(o["size"] ?? "") ?? 1200),
                              quality: CGFloat(Double(o["quality"] ?? "") ?? 0.92), input: input)
        out(["ok": true, "mode": mode, "sleeve": how, "confidence": conf, "output": output, "width": w, "height": h,
             "enhanced": o["enhance"] == "yes",
             "corners": ["tl": norm(q.tl), "tr": norm(q.tr), "br": norm(q.br), "bl": norm(q.bl)]])
    default:
        throw Fail(msg: "unknown mode \(mode)")
    }
} catch let e as Fail {
    out(["ok": false, "error": e.msg]); exit(1)
} catch {
    out(["ok": false, "error": "\(error)"]); exit(1)
}
