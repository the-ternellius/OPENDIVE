import Foundation
import SwiftUI

/// A small, closed data format. No model-supplied markup, paths or executable instructions.
struct PeepArtifact: Equatable, Sendable {
    fileprivate enum Content: Equatable, Sendable {
        case diagram([String], [[Int]])
        case table([String], [[Cell]])
        case model([Box])
    }

    fileprivate let content: Content
    private init(_ content: Content) { self.content = content }

    var summary: String {
        func count(_ n: Int, _ unit: String) -> String { "\(n) \(unit)" + (n == 1 ? "" : "s") }
        switch content {
        case let .diagram(nodes, edges): return "\(count(nodes.count, "node")) · \(count(edges.count, "arrow"))"
        case let .table(headers, rows): return "\(count(rows.count, "row")) · \(count(headers.count, "column"))"
        case let .model(boxes): return "3D model · \(boxes.count) " + (boxes.count == 1 ? "box" : "boxes")
        }
    }

    var ext: String {
        switch content {
        case .diagram: return "svg"
        case .table: return "csv"
        case .model: return "obj"
        }
    }

    var data: Data {
        switch content {
        case let .diagram(nodes, edges):
            return Data(Diagram(nodes, edges).svg.utf8)
        case let .table(headers, rows):
            let lines = [headers.map { Cell(text: $0) }] + rows
            return Data(lines.map { $0.map(\.csv).joined(separator: ",") + "\r\n" }.joined().utf8)
        case let .model(boxes):
            return Data(boxes.enumerated().map { $1.obj(index: $0) }.joined().utf8)
        }
    }

    static func parse(_ json: String) -> PeepArtifact? {
        guard json.utf8.count <= 256 * 1024,
              let object = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any],
              let type = object["type"] as? String else { return nil }

        // Foundation accepts trailing commas and collapses duplicate keys. Count the
        // actual separators outside strings so an object cannot have two meanings.
        var quoted = false, escaped = false, afterComma = false, keys = 0
        for byte in json.utf8 {
            if quoted {
                if escaped { escaped = false }
                else if byte == 92 { escaped = true }
                else if byte == 34 { quoted = false }
            } else {
                if [9, 10, 13, 32].contains(byte) { continue }
                if afterComma && (byte == 93 || byte == 125) { return nil }
                afterComma = byte == 44
                if byte == 34 { quoted = true }
                if byte == 58 { keys += 1 }
            }
        }

        func label(_ text: String) -> Bool {
            !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                text.utf8.count <= 512 && text.rangeOfCharacter(from: .controlCharacters) == nil &&
                !text.unicodeScalars.contains { $0.value == 0xFFFE || $0.value == 0xFFFF }
        }

        switch type {
        case "diagram":
            guard keys == 3, let nodes = object["nodes"] as? [String], (1...8).contains(nodes.count),
                  nodes.allSatisfy({ label($0) && $0.count <= 45 }),
                  let raw = object["edges"] as? [[Any]], raw.count <= 12 else { return nil }
            var edges: [[Int]] = []
            for pair in raw {
                guard pair.count == 2, let from = number(pair[0]), let to = number(pair[1]),
                      let a = Int(exactly: from), let b = Int(exactly: to), a != b,
                      nodes.indices.contains(a), nodes.indices.contains(b),
                      !edges.contains([a, b]) else { return nil }
                edges.append([a, b])
            }
            return PeepArtifact(.diagram(nodes, edges))
        case "table":
            guard keys == 3, let headers = object["headers"] as? [String],
                  (1...12).contains(headers.count), headers.allSatisfy(label),
                  let raw = object["rows"] as? [[Any]], (1...200).contains(raw.count) else { return nil }
            var rows: [[Cell]] = []
            for row in raw {
                guard row.count == headers.count else { return nil }
                var cells: [Cell] = []
                for value in row {
                    if let text = value as? String, text.utf8.count <= 4096, !text.contains("\0") {
                        cells.append(Cell(text: text))
                    } else if let numeric = value as? NSNumber, number(numeric) != nil {
                        cells.append(Cell(text: numeric.stringValue, numeric: true))
                    } else { return nil }
                }
                rows.append(cells)
            }
            return PeepArtifact(.table(headers, rows))
        case "model":
            guard let raw = object["boxes"] as? [[String: Any]], (1...48).contains(raw.count),
                  keys == 2 + raw.count * 2 else { return nil }
            var boxes: [Box] = []
            for item in raw {
                guard let start = item["origin"] as? [Any], start.count == 3,
                      let size = item["size"] as? [Any], size.count == 3 else { return nil }
                let p = start.compactMap(number), d = size.compactMap(number)
                guard p.count == 3, d.count == 3, p.allSatisfy({ abs($0) <= 1e6 }),
                      d.allSatisfy({ (1e-6...1e6).contains($0) }) else { return nil }
                boxes.append(Box(x: p[0], y: p[1], z: p[2], w: d[0], d: d[1], h: d[2]))
            }
            return PeepArtifact(.model(boxes))
        default: return nil
        }
    }

    private static func number(_ value: Any) -> Double? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(),
              n.doubleValue.isFinite else { return nil }
        return n.doubleValue
    }

    fileprivate struct Cell: Equatable, Sendable {
        let text: String
        var numeric = false

        var csv: String {
            if numeric { return text }
            // Quote every string and neutralize spreadsheet operators even after
            // spaces, invisible marks or compatibility normalization (e.g. fullwidth ＝).
            let normalized = text.precomposedStringWithCompatibilityMapping
            let first = normalized.unicodeScalars.first {
                !$0.properties.isWhitespace && $0.properties.generalCategory != .format &&
                    $0.properties.generalCategory != .control
            }
            let risky = first.map { "=+-@".unicodeScalars.contains($0) } ?? false
            let guardPrefix = risky || text.hasPrefix("\t") || text.hasPrefix("\r") || text.hasPrefix("\n")
            return "\"" + (guardPrefix ? "'" : "") + text.replacingOccurrences(of: "\"", with: "\"\"") + "\""
        }
    }

    fileprivate struct Box: Equatable, Sendable {
        let x, y, z, w, d, h: Double
        var vertices: [(Double, Double, Double)] {
            [z, z + h].flatMap { level in
                [(x,y,level), (x+w,y,level), (x+w,y+d,level), (x,y+d,level)]
            }
        }

        // Outward winding, Z up. First three faces face the isometric camera.
        static let faces = [[4,5,6,7], [1,2,6,5], [2,3,7,6], [0,3,2,1], [0,1,5,4], [3,0,4,7]]

        private func behind(_ other: Box) -> Bool {
            x + w <= other.x || y + d <= other.y || z + h <= other.z
        }

        // Sorting only by centre hides small objects at the far end of a large base.
        // Respect nonintersecting extents first, falling back to depth for cycles.
        static func painterOrder(_ boxes: [Box]) -> [Box] {
            var remaining = boxes.sorted { a,b in
                a.x+a.y+a.z+(a.w+a.d+a.h)/2 < b.x+b.y+b.z+(b.w+b.d+b.h)/2
            }
            var result: [Box] = []
            while !remaining.isEmpty {
                let next = remaining.firstIndex { box in
                    !remaining.contains { $0.behind(box) && !box.behind($0) }
                } ?? 0
                result.append(remaining.remove(at: next))
            }
            return result
        }

        func obj(index: Int) -> String {
            var result = "o Box_\(index + 1)\n"
            for (x,y,z) in vertices { result += "v \(x) \(y) \(z)\n" }
            for face in Self.faces {
                result += "f " + face.map { String(index * 8 + $0 + 1) }.joined(separator: " ") + "\n"
            }
            return result
        }
    }
}

/// Both renderers share the same node bounds, line breaks and arrow routing.
private struct Diagram {
    struct Node {
        let rect: CGRect
        let lines: [String]
    }
    struct Arrow {
        let path: [CGPoint]
        var head: [CGPoint] {
            let tip = path[path.count - 1], prev = path[path.count - 2]
            let angle = atan2(tip.y - prev.y, tip.x - prev.x)
            return [tip] + [-0.52, 0.52].map {
                CGPoint(x: tip.x - 5 * cos(angle + $0), y: tip.y - 5 * sin(angle + $0))
            }
        }
    }

    let nodes: [Node]
    let arrows: [Arrow]

    init(_ labels: [String], _ edges: [[Int]]) {
        let twoRows = labels.count > 3
        let columns = twoRows ? (labels.count + 1) / 2 : labels.count
        let step = min(136.0, 332.0 / Double(columns))
        let boxes = labels.enumerated().map { index, label -> Node in
            let lower = index >= columns
            let col = lower ? 2 * columns - index - 1 : index
            let x = 167.5 + (Double(col) - Double(columns - 1) / 2) * step
            let y = twoRows ? (lower ? 92.0 : 34.0) : 63.0
            let rect = CGRect(x: x - step / 2 + 8, y: y - 19, width: step - 16, height: 38)
            let limit = min(15, Int(rect.width / 6))
            let characters = Array(label)
            let perLine = max(limit, (characters.count + 2) / 3)
            let lines = stride(from: 0, to: characters.count, by: perLine).map {
                String(characters[$0..<min(characters.count, $0 + perLine)])
            }
            return Node(rect: rect, lines: lines)
        }
        nodes = boxes
        arrows = edges.enumerated().map { index, edge in
            let a = boxes[edge[0]].rect, b = boxes[edge[1]].rect
            let offset = edges.contains([edge[1], edge[0]]) ? (edge[0] < edge[1] ? -4.0 : 4.0) : 0
            if a.midY == b.midY && abs(edge[0] - edge[1]) == 1 {
                let right = a.midX < b.midX
                return Arrow(path: [CGPoint(x: right ? a.maxX : a.minX, y: a.midY + offset),
                                    CGPoint(x: right ? b.minX : b.maxX, y: b.midY + offset)])
            }
            let same = a.midY == b.midY
            let startY = same ? (a.midY <= 63 ? a.minY : a.maxY) : (a.midY < b.midY ? a.maxY : a.minY)
            let endY = same ? startY : (a.midY < b.midY ? b.minY : b.maxY)
            let lane = Double(index % 3 - 1) * 2.5
            let y = same ? startY + (a.midY <= 63 ? -9 : 9) + lane : 63 + lane
            let x1 = a.midX + offset, x2 = b.midX + offset
            return Arrow(path: [CGPoint(x: x1, y: startY), CGPoint(x: x1, y: y),
                                CGPoint(x: x2, y: y), CGPoint(x: x2, y: endY)])
        }
    }

    var svg: String {
        func points(_ path: [CGPoint]) -> String { path.map { "\($0.x),\($0.y)" }.joined(separator: " ") }
        var result = """
        <svg xmlns="http://www.w3.org/2000/svg" width="1340" height="504" viewBox="0 0 335 126">
        <rect width="335" height="126" fill="#f3f6fb"/>
        """
        for arrow in arrows {
            result += "<polyline points=\"\(points(arrow.path))\" stroke=\"#345bb6\" stroke-width=\"1.4\" fill=\"none\"/>"
            result += "<polygon points=\"\(points(arrow.head))\" fill=\"#345bb6\"/>"
        }
        for node in nodes {
            let r = node.rect
            result += "<rect x=\"\(r.minX)\" y=\"\(r.minY)\" width=\"\(r.width)\" height=\"38\" rx=\"7\" fill=\"white\" stroke=\"#b6c8e5\"/>"
            for (index, line) in node.lines.enumerated() {
                let safe = line.replacingOccurrences(of: "&", with: "&amp;")
                    .replacingOccurrences(of: "<", with: "&lt;").replacingOccurrences(of: ">", with: "&gt;")
                let y = r.midY + 3 + Double(2 * index - node.lines.count + 1) * 5.5
                let length = Double(line.count) * 6 > r.width - 8 ? " textLength=\"\(r.width - 8)\" lengthAdjust=\"spacingAndGlyphs\"" : ""
                result += "<text x=\"\(r.midX)\" y=\"\(y)\" text-anchor=\"middle\" font-family=\"sans-serif\" font-size=\"10\" font-weight=\"600\" fill=\"#112344\"\(length)>\(safe)</text>"
            }
        }
        return result + "</svg>"
    }
}

struct PeepArtifactView: View {
    let artifact: PeepArtifact

    var body: some View {
        Canvas { context, size in
            switch artifact.content {
            case let .diagram(nodes, edges):
                drawDiagram(Diagram(nodes, edges), in: &context)
            case let .table(headers, rows):
                drawTable(headers, rows, in: &context, size: size)
            case let .model(boxes):
                drawModel(boxes, in: &context, size: size)
            }
        }
        .frame(width: 335, height: 126)
        .background(Color(red: 0.953, green: 0.965, blue: 0.984))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .accessibilityLabel(artifact.summary)
    }

    private func stroke(_ points: [CGPoint], closed: Bool = false) -> Path {
        Path { path in
            path.addLines(points)
            if closed { path.closeSubpath() }
        }
    }

    private func label(_ value: String, in rect: CGRect, context: GraphicsContext, bold: Bool = false) {
        var ctx = context
        let text = ctx.resolve(Text(verbatim: value).font(.system(size: 10.5, weight: bold ? .semibold : .regular))
            .foregroundStyle(Color(red: 0.07, green: 0.14, blue: 0.27)))
        let width = text.measure(in: CGSize(width: 10000, height: 14)).width
        ctx.clip(to: Path(rect.insetBy(dx: 2, dy: -1)))
        ctx.translateBy(x: rect.midX, y: rect.midY)
        ctx.scaleBy(x: min(1, (rect.width - 8) / max(1, width)), y: 1)
        ctx.draw(text, at: .zero)
    }

    private func drawDiagram(_ diagram: Diagram, in ctx: inout GraphicsContext) {
        let ink = Color(red: 0.2, green: 0.36, blue: 0.71)
        for edge in diagram.arrows {
            ctx.stroke(stroke(edge.path), with: .color(ink), lineWidth: 1.4)
            ctx.fill(stroke(edge.head, closed: true), with: .color(ink))
        }
        for node in diagram.nodes {
            let box = Path(roundedRect: node.rect, cornerRadius: 7)
            ctx.fill(box, with: .color(.white))
            ctx.stroke(box, with: .color(ink.opacity(0.35)), lineWidth: 1)
            for (index, line) in node.lines.enumerated() {
                let y = node.rect.midY + Double(2 * index - node.lines.count + 1) * 5.5
                let row = CGRect(x: node.rect.minX, y: y - 5.5, width: node.rect.width, height: 11)
                label(line, in: row, context: ctx, bold: true)
            }
        }
    }

    private func drawTable(_ headers: [String], _ rows: [[PeepArtifact.Cell]], in ctx: inout GraphicsContext, size: CGSize) {
        let width = size.width / Double(min(4, headers.count))
        let sample = [headers] + rows.prefix(4).map { $0.map(\.text) }
        let height = size.height / Double(sample.count)
        for (i, row) in sample.enumerated() {
            for (j, value) in row.prefix(4).enumerated() {
                let rect = CGRect(x: Double(j) * width, y: Double(i) * height, width: width, height: height)
                ctx.fill(Path(rect), with: .color(i == 0 ? .blue.opacity(0.12) : i % 2 == 1 ? .white : .clear))
                ctx.stroke(Path(rect), with: .color(.gray.opacity(0.2)), lineWidth: 0.5)
                let limit = Int(width / 6)
                let plain = value.components(separatedBy: .newlines).joined(separator: " ")
                let short = plain.count > limit ? String(plain.prefix(limit - 1)) + "…" : plain
                label(short, in: rect, context: ctx, bold: i == 0)
            }
        }
    }

    private func drawModel(_ boxes: [PeepArtifact.Box], in ctx: inout GraphicsContext, size: CGSize) {
        // One projection and one scale for the entire model, including gaps and offsets.
        let projections = PeepArtifact.Box.painterOrder(boxes).map { box in
            box.vertices.map { x,y,z in CGPoint(x: (x-y) * sqrt(3)/2, y: (x+y)/2-z) }
        }
        let bounds = projections.joined().reduce(CGRect.null) { $0.union(CGRect(origin: $1, size: .zero)) }
        let scale = min((size.width - 24) / bounds.width, (size.height - 18) / bounds.height)
        let colors = [Color(red: 0.59, green: 0.81, blue: 1), Color(red: 0.14, green: 0.33, blue: 0.65),
                      Color(red: 0.24, green: 0.55, blue: 0.89)]
        for projected in projections {
            let points = projected.map {
                CGPoint(x: size.width / 2 + ($0.x - bounds.midX) * scale,
                        y: size.height / 2 + ($0.y - bounds.midY) * scale)
            }
            for (face, color) in zip(PeepArtifact.Box.faces, colors) {
                let shape = stroke(face.map { points[$0] }, closed: true)
                ctx.fill(shape, with: .color(color))
                ctx.stroke(shape, with: .color(.white.opacity(0.65)), lineWidth: 0.7)
            }
        }
    }
}
