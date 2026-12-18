import CoreGraphics
import CoreText
import ImageIO
import XCTest
@testable import OPENDIVE

/// All pixels come from an in-memory bitmap. No desktop, camera, microphone or permission dialogs.
final class NinjaTests: XCTestCase {
    private func canvas(_ width: Int, _ height: Int) throws -> CGContext {
        try XCTUnwrap(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 4 * width,
                                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    }

    private func label(_ text: String) throws -> CGImage {
        let ctx = try canvas(600, 180)
        ctx.setFillColor(CGColor(gray: 1, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: 600, height: 180))
        let line = NSAttributedString(string: text, attributes: [
            .init(kCTFontAttributeName as String): CTFontCreateWithName("HelveticaNeue" as CFString, 64, nil),
            .init(kCTForegroundColorAttributeName as String): CGColor(gray: 0, alpha: 1)
        ])
        ctx.textPosition = CGPoint(x: 64, y: 68)
        CTLineDraw(CTLineCreateWithAttributedString(line), ctx)
        return try XCTUnwrap(ctx.makeImage())
    }

    func testSpokenTargetsAndManualSelection() {
        XCTAssertEqual(NinjaText.label(from: "the Save As button, please."), "Save As")
        XCTAssertEqual(NinjaText.label(from: "кнопку «Календарь», пожалуйста"), "Календарь")
        XCTAssertEqual(NinjaText.label(from: "icon named Mail"), "Mail")
        XCTAssertEqual(NinjaText.label(from: nil), "")
    }

    func testVisionFindsLabelInsideLongerLine() async throws {
        let fixture = try label("Open Calendar")
        let hits: [CGRect], missing: [CGRect]
        do {
            hits = try await NinjaText.find("calendar", in: fixture)
            missing = try await NinjaText.find("Photos", in: fixture)
        } catch {
            throw XCTSkip("Vision unavailable in this test environment (\(error)).")
        }
        XCTAssertEqual(hits.count, 1)
        let word = try XCTUnwrap(hits.first)
        XCTAssertGreaterThan(word.minX, 0.30)
        XCTAssertLessThanOrEqual(word.maxX, 1)
        XCTAssertTrue(missing.isEmpty)
    }

    func testCutMovesAndClearsButReduceMotionStaysStill() throws {
        let image = try label("Open Calendar")
        func frame(_ time: Double, reduced: Bool = false) throws -> Data {
            let ctx = try canvas(380, 300)
            let cut = NinjaCut(image: image, area: CGRect(x: 40, y: 160, width: 300, height: 90), reduced: reduced)
            cut.draw(in: ctx, at: time)
            return Data(bytes: try XCTUnwrap(ctx.data), count: ctx.bytesPerRow * ctx.height)
        }
        XCTAssertNotEqual(try frame(0.23), try frame(0.43))
        XCTAssertEqual(try frame(0.96), try frame(0))
        XCTAssertEqual(try frame(0.05, reduced: true), try frame(0.36, reduced: true))
        XCTAssertNotEqual(try frame(0.05, reduced: true), try frame(0))
    }

    func testPhotoOrientationSizeAndMetadata() throws {
        let ctx = try canvas(3200, 1800)
        let bytes = NSMutableData()
        let dst = try XCTUnwrap(CGImageDestinationCreateWithData(bytes, "public.jpeg" as CFString, 1, nil))
        let metadata = [kCGImagePropertyOrientation: 6,
                        kCGImagePropertyExifDictionary: [kCGImagePropertyExifUserComment: "private-mark"]] as CFDictionary
        CGImageDestinationAddImage(dst, try XCTUnwrap(ctx.makeImage()), metadata)
        XCTAssertTrue(CGImageDestinationFinalize(dst))
        let jpeg = try XCTUnwrap(PeepCamera.attachment(from: bytes as Data))
        XCTAssertLessThanOrEqual(jpeg.base64EncodedData().count, 3_000_000)
        let result = try XCTUnwrap(CGImageSourceCreateWithData(jpeg as CFData, nil))
        XCTAssertEqual(CGImageSourceGetType(result) as String?, "public.jpeg")
        let properties = try XCTUnwrap(CGImageSourceCopyPropertiesAtIndex(result, 0, nil) as NSDictionary?)
        XCTAssertEqual(properties[kCGImagePropertyPixelWidth] as? Int, 864)
        XCTAssertEqual(properties[kCGImagePropertyPixelHeight] as? Int, 1536)
        XCTAssertFalse(properties.description.contains("private-mark"))
        XCTAssertNil(PeepCamera.attachment(from: Data([1, 2, 3])))
    }
}
