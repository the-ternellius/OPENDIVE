import CoreGraphics
import CoreText
import ImageIO
import XCTest
@testable import OPENDIVE

final class ScanTests: XCTestCase {
    // Encode mirrored pixels and EXIF metadata so the recognizer must honor orientation.
    private func fixture(blank: Bool = false) throws -> Data {
        let ctx = try XCTUnwrap(CGContext(data: nil, width: 900, height: 220, bitsPerComponent: 8, bytesPerRow: 3600,
                                         space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        ctx.setFillColor(CGColor(gray: 1, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: 900, height: 220))
        if !blank {
            ctx.translateBy(x: 900, y: 0)
            ctx.scaleBy(x: -1, y: 1)
            let label = NSAttributedString(string: "Invoice 74286", attributes: [
                .init(kCTFontAttributeName as String): CTFontCreateWithName("HelveticaNeue" as CFString, 88, nil),
                .init(kCTForegroundColorAttributeName as String): CGColor(gray: 0, alpha: 1)
            ])
            ctx.textPosition = CGPoint(x: 75, y: 72)
            CTLineDraw(CTLineCreateWithAttributedString(label), ctx)
        }
        let bytes = NSMutableData()
        let dst = try XCTUnwrap(CGImageDestinationCreateWithData(bytes, "public.jpeg" as CFString, 1, nil))
        CGImageDestinationAddImage(dst, try XCTUnwrap(ctx.makeImage()), [kCGImagePropertyOrientation: 2] as CFDictionary)
        XCTAssertTrue(CGImageDestinationFinalize(dst))
        return bytes as Data
    }

    func testReadsOrientedPhotoWithRealVision() async throws {
        let text = try await PeepScan.read(fixture())
        XCTAssertTrue(text.localizedCaseInsensitiveContains("Invoice"), text)
        XCTAssertTrue(text.contains("74286"), text)
    }

    func testRejectsEmptyAndInvalidPhotos() async throws {
        do { _ = try await PeepScan.read(fixture(blank: true)); XCTFail("Accepted blank photo") }
        catch PeepScan.Failure.empty {}
        do { _ = try await PeepScan.read(Data([0, 1])); XCTFail("Accepted malformed photo") }
        catch PeepScan.Failure.invalid {}
        do { _ = try await PeepScan.read(Data(count: 12 * 1024 * 1024 + 1)); XCTFail("Accepted oversized photo") }
        catch PeepScan.Failure.oversized {}
    }

    func testCancellation() async throws {
        let image = try fixture()
        let task = Task { try await PeepScan.read(image) }
        task.cancel()
        do { _ = try await task.value; XCTFail("Cancelled scan returned text") }
        catch is CancellationError {}
    }
}
