import XCTest

/// App speed on a day of listening (21,600 segments, 96 sessions, seeded by the debug-only `-earSeedDay`): launch,
/// opening each sheet from the ⋯ menu, and scrolling the transcript. Opt-in: TEST_RUNNER_EAR_PERF=1.
final class PerformanceUITests: XCTestCase {
    override func setUpWithError() throws {
        try XCTSkipUnless(ProcessInfo.processInfo.environment["EAR_PERF"] != nil, "set TEST_RUNNER_EAR_PERF=1")
        continueAfterFailure = false
    }

    @MainActor
    private func launched() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = [
            "-earOnboarded", "YES", "-earSeedDay", "YES", "-earRetentionMinutes", "1440", "-earDemo", "NO",
            "-earAutostart", "NO",
        ]
        app.launch()
        XCTAssertTrue(app.buttons["listenButton"].waitForExistence(timeout: 30))
        return app
    }

    /// SwiftUI's Menu label fails XCUITest's scroll-to-visible step; a coordinate tap skips it.
    @MainActor
    private func open(_ app: XCUIApplication, _ item: String) {
        app.buttons["moreMenu"].coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        let button = app.buttons[item]
        XCTAssertTrue(button.waitForExistence(timeout: 5), "menu item \(item)")
        button.tap()
    }

    @MainActor
    private func dismissSheet(_ app: XCUIApplication) {  // drag the sheet down by its top edge
        let top = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.07))
        top.press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.98)))
        let listen = app.buttons["listenButton"]
        let deadline = Date().addingTimeInterval(5)
        while !listen.isHittable, Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.1)) }
    }

    /// The app's own signpost interval, menu tap to content on screen (Perf.swift); XCUITest's waits poll about once
    /// a second, too coarse to time a sheet.
    @MainActor
    private func measureOpening(
        _ item: String, signpost: String, until ready: @escaping (XCUIApplication) -> XCUIElement
    ) {
        let app = launched()
        let options = XCTMeasureOptions()
        options.iterationCount = 5
        let metric = XCTOSSignpostMetric(subsystem: "org.example.clipir-ear", category: "perf", name: signpost)
        measure(metrics: [metric], options: options) {
            open(app, item)
            XCTAssertTrue(ready(app).waitForExistence(timeout: 20), "\(item) content")
            dismissSheet(app)
        }
    }

    @MainActor
    func testLaunch() {
        _ = launched()  // seeds once
        let options = XCTMeasureOptions()
        options.iterationCount = 5
        measure(metrics: [XCTApplicationLaunchMetric(waitUntilResponsive: true)], options: options) {
            let app = XCUIApplication()
            app.launchArguments = ["-earOnboarded", "YES", "-earRetentionMinutes", "1440", "-earDemo", "NO"]
            app.launch()
        }
    }

    @MainActor
    func testOpenTranscript() {
        measureOpening("Transcript", signpost: "OpenTranscript") { $0.collectionViews.cells.element(boundBy: 1) }
    }

    @MainActor
    func testOpenReview() {
        measureOpening("Review and export", signpost: "OpenReview") {
            $0.staticTexts.containing(NSPredicate(format: "label CONTAINS 'questions'")).firstMatch
        }
    }

    @MainActor
    func testOpenSettings() {
        measureOpening("Settings", signpost: "OpenSettings") { $0.descendants(matching: .any)["macStatus"] }
    }

    /// Startup work inside the app (AppModel.init) and the transcript load that follows it.
    @MainActor
    func testStartupWork() {
        _ = launched()  // seeds once
        let options = XCTMeasureOptions()
        options.iterationCount = 5
        let metrics = ["AppModelInit", "LoadSegments"].map {
            XCTOSSignpostMetric(subsystem: "org.example.clipir-ear", category: "perf", name: $0)
        }
        measure(metrics: metrics, options: options) {
            let app = XCUIApplication()
            app.launchArguments = ["-earOnboarded", "YES", "-earRetentionMinutes", "1440", "-earDemo", "NO"]
            app.launch()
            XCTAssertTrue(app.buttons["listenButton"].waitForExistence(timeout: 30))
            sleep(2)  // the transcript load finishes after the first frame
        }
    }

    /// Ten seconds of listening to a recorded lecture with a day of transcript behind it: the app's CPU time.
    @MainActor
    func testListeningCPU() throws {
        let fixtures = try XCTUnwrap(ProcessInfo.processInfo.environment["EAR_FIXTURES"], "TEST_RUNNER_EAR_FIXTURES")
        _ = launched()  // seeds once
        let options = XCTMeasureOptions()
        options.iterationCount = 3
        options.invocationOptions = [.manuallyStart, .manuallyStop]
        let app = XCUIApplication()
        app.launchEnvironment["CLIPIR_EAR_FIXTURES"] = fixtures
        app.launchArguments = [
            "-earOnboarded", "YES", "-earRetentionMinutes", "1440", "-earDemo", "NO", "-earSource",
            "fixture:lecture_en_02", "-earAutostart", "YES",
        ]
        measure(metrics: [XCTCPUMetric(application: app)], options: options) {
            app.launch()
            XCTAssertTrue(app.buttons["moreMenu"].waitForExistence(timeout: 30))
            startMeasuring()
            sleep(10)
            stopMeasuring()
            app.terminate()
        }
    }

    @MainActor
    func testScrollTranscript() {
        let app = launched()
        open(app, "Transcript")
        let list = app.collectionViews.firstMatch
        XCTAssertTrue(list.cells.element(boundBy: 1).waitForExistence(timeout: 20))
        let options = XCTMeasureOptions()
        options.invocationOptions = [.manuallyStop]
        options.iterationCount = 5
        measure(
            metrics: [
                XCTOSSignpostMetric.scrollDecelerationMetric, XCTCPUMetric(application: app),
                XCTMemoryMetric(application: app),
            ],
            options: options
        ) {
            list.swipeUp(velocity: .fast)
            stopMeasuring()
            list.swipeDown(velocity: .fast)
        }
    }
}
