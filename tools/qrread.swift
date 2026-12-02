// Reads QR codes in an image with macOS's own Core Image, for Arkstead's "Open a cassette code".
// Build:  swiftc -O tools/qrread.swift -o bin/qrread      Use:  bin/qrread picture.jpg  → one code per line
import CoreImage
import Foundation
let det = CIDetector(ofType: CIDetectorTypeQRCode, context: nil, options: [CIDetectorAccuracy: CIDetectorAccuracyHigh])!
var found = false
for p in CommandLine.arguments.dropFirst() {
    guard let img = CIImage(contentsOf: URL(fileURLWithPath: p)) else { continue }
    for f in det.features(in: img) { if let s = (f as? CIQRCodeFeature)?.messageString { print(s); found = true } }
}
exit(found ? 0 : 1)
