import Foundation
import AppKit
import Vision

// Usage: vision_ocr <image.png>
// Output: JSON array of recognized text lines, top-to-bottom.
let args = CommandLine.arguments
guard args.count >= 2 else {
    FileHandle.standardError.write(Data("usage: vision_ocr <image>\n".utf8))
    exit(2)
}
guard let image = NSImage(contentsOfFile: args[1]),
      let tiff = image.tiffRepresentation,
      let bitmap = NSBitmapImageRep(data: tiff),
      let cg = bitmap.cgImage else {
    FileHandle.standardError.write(Data("cannot read image\n".utf8))
    exit(3)
}
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
do {
    try handler.perform([request])
} catch {
    FileHandle.standardError.write(Data("vision failed: \(error)\n".utf8))
    exit(4)
}
var rows: [[String: Any]] = []
for observation in (request.results ?? []) {
    guard let candidate = observation.topCandidates(1).first else { continue }
    let box = observation.boundingBox
    rows.append([
        "text": candidate.string,
        "confidence": Double(candidate.confidence),
        "x": Double(box.origin.x), "y": Double(box.origin.y),
        "w": Double(box.size.width), "h": Double(box.size.height)
    ])
}
// Vision bounding boxes are bottom-left; sort visually top-to-bottom.
rows.sort { a, b in
    let ay = (a["y"] as? Double ?? 0), by = (b["y"] as? Double ?? 0)
    if abs(ay - by) > 0.01 { return ay > by }
    return (a["x"] as? Double ?? 0) < (b["x"] as? Double ?? 0)
}
let data = try JSONSerialization.data(withJSONObject: rows, options: [.sortedKeys])
FileHandle.standardOutput.write(data)
