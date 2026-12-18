import XCTest
@testable import OPENDIVE

final class AssistantTests: XCTestCase {
    func testAddressing() {
        XCTAssertNil(PeepShortcuts.addressed("About Peep, look up Venice", name: "Peep"))
        XCTAssertNil(PeepShortcuts.addressed("Peeping birds", name: "Peep"))
        XCTAssertNil(PeepShortcuts.addressed("Peep, take a photo", name: "Jane"))
        XCTAssertEqual(PeepShortcuts.addressed("Эй, Пип, найди картинки Рима", name: "Peep"), "найди картинки Рима")
        XCTAssertEqual(PeepShortcuts.addressed("Jane, can you help?", name: "Jane"), "can you help?")
    }

    func testLocalTools() {
        XCTAssertEqual(PeepShortcuts.parse("Найди картинки Рима"), .search("Рима", true))
        XCTAssertEqual(PeepShortcuts.parse("Find images of Florence"), .search("Florence", true))
        XCTAssertEqual(PeepShortcuts.parse("Cerca immagini di Capri"), .search("Capri", true))
        XCTAssertEqual(PeepShortcuts.parse("/web 電車"), .search("電車", false))
        XCTAssertEqual(PeepShortcuts.parse("Найди в интернете метеориты"), .search("метеориты", false))
        XCTAssertEqual(PeepShortcuts.parse("Запиши в заметки: Звонок в 16:00."), .note("Звонок в 16:00."))
        XCTAssertEqual(PeepShortcuts.parse("Разрежь кнопку Отмена"), .slice("кнопку Отмена"))
        XCTAssertNil(PeepShortcuts.parse("Don't take a photo"))
        XCTAssertNil(PeepShortcuts.parse("Please explain how to find images of Italy"))
        XCTAssertNil(PeepShortcuts.parse("Не разрежь экран"))
    }

    func testExplicitLongTaskPrefix() {
        XCTAssertNil(PeepShortcuts.longTask("/long"))
        XCTAssertNil(PeepShortcuts.longTask("/long   "))
        XCTAssertNil(PeepShortcuts.longTask("explain /long text"))
        XCTAssertNil(PeepShortcuts.longTask("/longer test"))
        XCTAssertEqual(PeepShortcuts.longTask("/long   проверь макет"), "проверь макет")
    }

    func testOneShotNeedsExplicitRequest() {
        XCTAssertEqual(PeepShortcuts.route("Возьми управление, открой календарь")?.0, .act)
        XCTAssertEqual(PeepShortcuts.route("Возьми управление, открой календарь")?.1, "открой календарь")
        XCTAssertEqual(PeepShortcuts.route("/show What's wrong?")?.0, .show)
        XCTAssertEqual(PeepShortcuts.route("Just explain the menu")?.0, .ask)
        XCTAssertNil(PeepShortcuts.route("do the dishes"))
        XCTAssertNil(PeepShortcuts.route("do:"))
        XCTAssertNil(PeepShortcuts.route("Can you take control?"))
        XCTAssertNil(PeepShortcuts.route("Не возьми управление"))
    }
}
