import Foundation
import SwiftUI
import XCTest
@testable import OPENDIVE

final class ArtifactTests: XCTestCase {
    private let diagram = #"{"type":"diagram","nodes":["A&B","<script>alert(1)</script>","Ship"],"edges":[[0,1],[1,2],[2,0]]}"#
    private let table = #"{"type":"table","headers":["City","Price"],"rows":[["Rome",25],["Turin",-1.5],["Milan",0]]}"#
    private let model = #"{"type":"model","boxes":[{"origin":[0,0,0],"size":[4,3,1]},{"origin":[-1,0,1],"size":[2,1,1]}]}"#

    func testDiagramIsWellFormedAndContainsOnlyTextLabels() throws {
        let artifact = try XCTUnwrap(PeepArtifact.parse(diagram))
        XCTAssertEqual(artifact.ext, "svg")
        let svg = try XMLDocument(data: artifact.data)
        XCTAssertEqual(svg.rootElement()?.name, "svg")
        XCTAssertEqual(try svg.nodes(forXPath: "//*[local-name()='polygon']").count, 3)
        XCTAssertEqual(try svg.nodes(forXPath: "//*[local-name()='script']").count, 0)
        let labels = try svg.nodes(forXPath: "//*[local-name()='text']").compactMap(\.stringValue).joined()
        XCTAssertEqual(labels, "A&B<script>alert(1)</script>Ship")
    }

    func testRejectsUnexpectedOrAmbiguousData() {
        for input in [
            "Here is your result \(table)", "~~~json\n\(table)\n~~~", table + table,
            #"{"type":"table","headers":["A"],"rows":[["value"]],"url":"http://example.org"}"#,
            #"{"type":"diagram","type":"diagram","nodes":["A"],"edges":[]}"#,
            #"{"type":"diagram","nodes":["A",],"edges":[]}"#,
            #"{"type":"diagram","nodes":["A"],"edges":[[0,0]]}"#,
            #"{"type":"diagram","nodes":["A"],"edges":[[0,1]]}"#,
            #"{"type":"diagram","nodes":["A","B"],"edges":[[false,1]]}"#,
            #"{"type":"diagram","nodes":["A","B"],"edges":[[0.4,1]]}"#,
            #"{"type":"diagram","nodes":["A","B"],"edges":[[0,1],[0,1]]}"#,
            #"{"type":"table","headers":["A","B"],"rows":[["one"]]}"#,
            #"{"type":"table","headers":["A"],"rows":[[true]]}"#,
            #"{"type":"model","boxes":[{"origin":[0,0,0],"size":[1,1,0]}]}"#,
            #"{"type":"model","boxes":[{"origin":[0,false,0],"size":[1,1,1]}]}"#,
            #"{"type":"model","boxes":[{"origin":[0,0,0],"size":[1,1,1e99]}]}"#,
            #"{"type":"model","boxes":[{"origin":[0,0,0],"size":[1,1,-1]}]}"#,
            #"{"type":"model","boxes":[]}"#,
            String(repeating: " ", count: 256 * 1024) + table
        ] {
            XCTAssertNil(PeepArtifact.parse(input), String(input.prefix(80)))
        }
    }

    func testCSVNeutralizesFormulasAndQuotesWithoutChangingNumbers() throws {
        let input = #"{"type":"table","headers":["=cmd","Price"],"rows":[["He said \"A,B\"\nNext",-1.5],[" +SUM(A1)","\t@SUM(A1)"],["\u200B-4","＝1+1"]]}"#
        let artifact = try XCTUnwrap(PeepArtifact.parse(input))
        XCTAssertEqual(artifact.ext, "csv")
        let expected = "\"'=cmd\",\"Price\"\r\n\"He said \"\"A,B\"\"\nNext\",-1.5\r\n" +
            "\"' +SUM(A1)\",\"'\t@SUM(A1)\"\r\n\"'\u{200B}-4\",\"'＝1+1\"\r\n"
        XCTAssertEqual(String(decoding: artifact.data, as: UTF8.self), expected)
    }

    func testOBJOffsetsAndSeparateIndices() throws {
        let artifact = try XCTUnwrap(PeepArtifact.parse(model))
        XCTAssertEqual(artifact.ext, "obj")
        let lines = String(decoding: artifact.data, as: UTF8.self).split(separator: "\n")
        XCTAssertEqual(lines.filter { $0.hasPrefix("v ") }.count, 16)
        XCTAssertEqual(lines.filter { $0.hasPrefix("f ") }.count, 12)
        XCTAssertTrue(lines.contains("v 4.0 3.0 1.0"))
        XCTAssertTrue(lines.contains("v -1.0 0.0 1.0"))
        XCTAssertTrue(lines.contains("f 13 14 15 16"))
    }

    @MainActor
    func testPreviewFitsCard() throws {
        for json in [diagram, table, model] {
            let item = try XCTUnwrap(PeepArtifact.parse(json))
            let renderer = ImageRenderer(content: PeepArtifactView(artifact: item))
            renderer.scale = 1
            let image = try XCTUnwrap(renderer.cgImage)
            XCTAssertEqual(image.width, 335)
            XCTAssertEqual(image.height, 126)
        }
    }
}
