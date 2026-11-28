// The Vigil for Mac: one window holding two pages, The Vigil's headlines and
// the Monitor the Situation map, with a switch in the toolbar between them.
//
// Each page loads the first time it is shown and then stays loaded, so
// switching is instant and the map keeps its place. A Mac app can show monitor-the-situation.com
// directly; a web page cannot, because that site forbids being shown inside
// other pages (it sends "X-Frame-Options: DENY").
//
// Build with build_app.sh in this folder.

import Cocoa
import WebKit

let headlinesURL = URL(string: "https://william-curt.github.io/daily-dossier/")!
let mapURL = URL(string: "https://monitor-the-situation.com/")!

/// One page of the app: a web view plus the rules for where its links go.
@MainActor
final class Page: NSObject, WKNavigationDelegate, WKUIDelegate {
    let webView: WKWebView
    let home: URL
    /// Addresses that open inside this page; anything else opens in the normal browser.
    let staysInside: (URL) -> Bool

    init(home: URL, staysInside: @escaping (URL) -> Bool, messages: WKScriptMessageHandler? = nil) {
        let config = WKWebViewConfiguration()
        if let messages {
            // Lets the page's Claude buttons send requests to the app (see ClaudeRunner).
            config.userContentController.add(messages, name: "vigil")
        }
        config.mediaTypesRequiringUserActionForPlayback = []   // the video player starts on click
        config.preferences.isElementFullscreenEnabled = true   // videos can go full screen
        // Sites check for "Safari" to decide whether a browser is supported.
        config.applicationNameForUserAgent = "Version/18.0 Safari/605.1.15"
        webView = WKWebView(frame: .zero, configuration: config)
        self.home = home
        self.staysInside = staysInside
        super.init()
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
    }

    /// Pages load the first time they are shown, then stay loaded. A page that
    /// starts loading while hidden gets no chance to draw, and the map site
    /// stays blank if it starts that way.
    private var loaded = false
    func loadIfNeeded() {
        guard !loaded else { return }
        loaded = true
        webView.load(URLRequest(url: home))
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .allow }
        // Frames inside the page (the YouTube player, the price ticker) load normally,
        // and new-window links are handled below.
        if action.targetFrame == nil || action.targetFrame?.isMainFrame == false { return .allow }
        if ["about", "blob", "data"].contains(url.scheme ?? "") || staysInside(url) { return .allow }
        NSWorkspace.shared.open(url)   // e.g. a headline: read it in the normal browser
        return .cancel
    }

    // Links that ask for a new window (target="_blank": every headline) open in the normal browser.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }
}

/// Runs the page's two Claude buttons. The page sends {kind: "run", task, model,
/// effort, id}; this fetches the material and instructions the site publishes
/// (ask.json), hands them to the `claude` command-line tool, and passes the
/// answer back to the page piece by piece as window.vigilClaude({...}).
///
/// The tool runs with no tools at all (--tools ""): the material is text from
/// outside websites, and with no tools Claude can only write an answer.
@MainActor
final class ClaudeRunner: NSObject, WKScriptMessageHandler {
    weak var webView: WKWebView?
    private var process: Process?
    private var runID = 0

    static let tasks: Set<String> = ["summary", "reading"]
    static let models: Set<String> = ["claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5"]
    static let efforts: Set<String> = ["low", "medium", "high", "xhigh", "max"]

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        // Only the headlines page itself may ask, never a frame inside it (the ticker, a video).
        guard message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.host == headlinesURL.host,
              let body = message.body as? [String: Any],
              let kind = body["kind"] as? String,
              let id = body["id"] as? Int else { return }
        if kind == "cancel" {
            if id == runID { stop() }
            return
        }
        guard kind == "run",
              let task = body["task"] as? String, Self.tasks.contains(task),
              let model = body["model"] as? String, Self.models.contains(model),
              let effort = body["effort"] as? String, Self.efforts.contains(effort) else { return }
        stop()
        runID = id
        Task { await self.start(id: id, task: task, model: model, effort: effort) }
    }

    func stop() {
        if let process, process.isRunning { process.terminate() }
        process = nil
    }

    private func send(_ message: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: message),
              let json = String(data: data, encoding: .utf8) else { return }
        webView?.evaluateJavaScript("window.vigilClaude && window.vigilClaude(\(json))")
    }

    private func fail(_ id: Int, _ text: String) {
        send(["id": id, "type": "error", "message": text])
    }

    static func findClaude() -> URL? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        for path in ["\(home)/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
        where FileManager.default.isExecutableFile(atPath: path) {
            return URL(fileURLWithPath: path)
        }
        return nil
    }

    private func start(id: Int, task: String, model: String, effort: String) async {
        // 1. The material and instructions, fresh from the site.
        let askURL = headlinesURL.appendingPathComponent("ask.json")
        let request = URLRequest(url: askURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
        guard let (data, _) = try? await URLSession.shared.data(for: request),
              let ask = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let digest = ask["digest"] as? String,
              let tasks = ask["tasks"] as? [String: Any],
              let spec = tasks[task] as? [String: Any],
              let system = spec["system"] as? String,
              let instruction = spec["instruction"] as? String else {
            return fail(id, "Couldn't fetch today's material from the site. Check the internet connection and try again.")
        }
        guard id == runID else { return }  // replaced while fetching
        let built = (ask["built"] as? String).map { $0.replacingOccurrences(of: "T", with: " ").replacingOccurrences(of: "Z", with: " UTC") } ?? ""

        // 2. The claude command-line tool.
        guard let claude = Self.findClaude() else {
            return fail(id, "Claude Code's command-line tool isn't installed, so the buttons can't reach Claude.")
        }
        let process = Process()
        process.executableURL = claude
        process.arguments = ["-p", instruction,
                             "--model", model, "--effort", effort,
                             "--tools", "",
                             "--system-prompt", system,
                             "--no-session-persistence",
                             "--output-format", "stream-json", "--include-partial-messages", "--verbose"]
        // An empty folder of its own, so no project's instructions are picked up.
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("The Vigil", isDirectory: true)
        try? FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        process.currentDirectoryURL = support
        var env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        env["PATH"] = "\(home)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" + (env["PATH"].map { ":" + $0 } ?? "")
        process.environment = env

        let input = Pipe(), output = Pipe(), errors = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors

        // 3. Read the answer as it streams: one JSON message per line.
        let reader = StreamReader()
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty {  // the tool closed its output: nothing more will come
                handle.readabilityHandler = nil
                return
            }
            for line in reader.lines(adding: chunk) {
                guard let message = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else { continue }
                Task { @MainActor in self?.handle(message, id: id, model: model, effort: effort, built: built) }
            }
        }
        process.terminationHandler = { [weak self] finished in
            let stderr = String(data: errors.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            let status = finished.terminationStatus, reason = finished.terminationReason
            Task { @MainActor in
                // The last lines of output can still be on their way when the tool
                // exits; give them a moment before deciding there was no answer.
                try? await Task.sleep(nanoseconds: 500_000_000)
                guard let self, id == self.runID else { return }
                if reason == .uncaughtSignal { return }  // stopped on purpose
                if status != 0 && !self.answered {
                    let detail = stderr.split(separator: "\n").last.map(String.init) ?? "exit status \(status)"
                    self.fail(id, "Claude didn't answer: \(detail)")
                }
            }
        }

        answered = false
        do {
            try process.run()
        } catch {
            return fail(id, "Couldn't start Claude Code's command-line tool: \(error.localizedDescription)")
        }
        self.process = process
        input.fileHandleForWriting.write(Data(digest.utf8))
        try? input.fileHandleForWriting.close()
    }

    private var answered = false

    private func handle(_ message: [String: Any], id: Int, model: String, effort: String, built: String) {
        guard id == runID else { return }
        switch message["type"] as? String {
        case "stream_event":
            // {"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"..."}}}
            if let event = message["event"] as? [String: Any],
               event["type"] as? String == "content_block_delta",
               let delta = event["delta"] as? [String: Any],
               delta["type"] as? String == "text_delta",
               let text = delta["text"] as? String {
                send(["id": id, "type": "delta", "text": text])
            }
        case "result":
            answered = true
            let text = message["result"] as? String ?? ""
            if message["is_error"] as? Bool == true {
                if text.localizedCaseInsensitiveContains("not logged in") {
                    fail(id, "Claude Code's command-line tool isn't signed in. Open Terminal, run: claude auth login — then press the button again.")
                } else {
                    fail(id, "Claude stopped with an error: \(text)")
                }
            } else {
                send(["id": id, "type": "done", "text": text, "model": model, "effort": effort, "built": built])
            }
        default:
            break
        }
    }
}

/// Splits a byte stream into lines; the stream can break mid-line between reads.
final class StreamReader: @unchecked Sendable {
    private var buffer = Data()
    private let lock = NSLock()

    func lines(adding chunk: Data) -> [Data] {
        lock.lock(); defer { lock.unlock() }
        buffer.append(chunk)
        var lines: [Data] = []
        while let newline = buffer.firstIndex(of: 0x0A) {
            lines.append(buffer[buffer.startIndex..<newline])
            buffer.removeSubrange(buffer.startIndex...newline)
        }
        return lines
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSToolbarDelegate {
    let claudeRunner = ClaudeRunner()
    let names = ["Headlines", "Situation Map"]
    var pages: [Page] = []
    var window: NSWindow!
    let switcher = NSSegmentedControl()
    let switchID = NSToolbarItem.Identifier("switch")
    let reloadID = NSToolbarItem.Identifier("reload")

    func applicationDidFinishLaunching(_ notification: Notification) {
        pages = [
            Page(home: headlinesURL,
                 staysInside: { $0.host == headlinesURL.host && $0.path.hasPrefix(headlinesURL.path) },
                 messages: claudeRunner),
            // The map may send you through a sign-in page on another site, so it keeps everything.
            Page(home: mapURL, staysInside: { _ in true }),
        ]
        claudeRunner.webView = pages[0].webView

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 880),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "The Vigil"
        window.center()
        window.setFrameAutosaveName("TheVigilWindow")   // remembers size and position

        let holder = NSView()
        for page in pages {
            let view = page.webView
            view.translatesAutoresizingMaskIntoConstraints = false
            holder.addSubview(view)
            NSLayoutConstraint.activate([
                view.leadingAnchor.constraint(equalTo: holder.leadingAnchor),
                view.trailingAnchor.constraint(equalTo: holder.trailingAnchor),
                view.topAnchor.constraint(equalTo: holder.topAnchor),
                view.bottomAnchor.constraint(equalTo: holder.bottomAnchor),
            ])
        }
        window.contentView = holder

        switcher.segmentCount = names.count
        for (i, name) in names.enumerated() {
            switcher.setLabel(name, forSegment: i)
            switcher.setToolTip("\(name) (⌘\(i + 1))", forSegment: i)
        }
        switcher.trackingMode = .selectOne
        switcher.target = self
        switcher.action = #selector(switched(_:))

        let toolbar = NSToolbar(identifier: "TheVigilToolbar")
        toolbar.delegate = self
        toolbar.displayMode = .iconOnly
        window.toolbar = toolbar
        window.toolbarStyle = .unified

        buildMenus()
        show(UserDefaults.standard.integer(forKey: "page"))   // the page you had open last time
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func show(_ index: Int) {
        let index = pages.indices.contains(index) ? index : 0
        for (i, page) in pages.enumerated() { page.webView.isHidden = (i != index) }
        pages[index].loadIfNeeded()
        switcher.selectedSegment = index
        window.subtitle = names[index]
        window.makeFirstResponder(pages[index].webView)   // arrow keys and space scroll the page
        UserDefaults.standard.set(index, forKey: "page")
    }

    var current: Int { switcher.selectedSegment }

    @objc func switched(_ sender: NSSegmentedControl) { show(sender.selectedSegment) }
    @objc func showHeadlines(_ sender: Any?) { show(0) }
    @objc func showMap(_ sender: Any?) { show(1) }
    @objc func toggle(_ sender: Any?) { show(current == 0 ? 1 : 0) }
    @objc func reload(_ sender: Any?) { pages[current].webView.reload() }
    @objc func goHome(_ sender: Any?) { pages[current].webView.load(URLRequest(url: pages[current].home)) }

    // MARK: toolbar: the switch in the middle, reload on the right

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        [.flexibleSpace, switchID, .flexibleSpace, reloadID]
    }

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        toolbarDefaultItemIdentifiers(toolbar)
    }

    func toolbar(_ toolbar: NSToolbar, itemForItemIdentifier id: NSToolbarItem.Identifier,
                 willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        let item = NSToolbarItem(itemIdentifier: id)
        if id == switchID {
            item.view = switcher
            item.label = "Page"
        } else if id == reloadID {
            let image = NSImage(systemSymbolName: "arrow.clockwise", accessibilityDescription: "Reload")!
            let button = NSButton(image: image, target: self, action: #selector(reload(_:)))
            button.bezelStyle = .texturedRounded
            item.view = button
            item.label = "Reload"
            item.toolTip = "Reload this page (⌘R)"
        }
        return item
    }

    // MARK: menus (the Edit menu makes copy and paste work, e.g. in the map's chat)

    func buildMenus() {
        let main = NSMenu()

        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About The Vigil", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide The Vigil", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit The Vigil", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        main.addItem(submenu: appMenu, title: "The Vigil")

        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        main.addItem(submenu: edit, title: "Edit")

        let view = NSMenu(title: "View")
        view.addItem(withTitle: "Headlines", action: #selector(showHeadlines(_:)), keyEquivalent: "1").target = self
        view.addItem(withTitle: "Situation Map", action: #selector(showMap(_:)), keyEquivalent: "2").target = self
        let toggleItem = view.addItem(withTitle: "Switch Page", action: #selector(toggle(_:)), keyEquivalent: "\t")
        toggleItem.keyEquivalentModifierMask = [.control]   // ⌃Tab flips between the two
        toggleItem.target = self
        view.addItem(.separator())
        view.addItem(withTitle: "Reload", action: #selector(reload(_:)), keyEquivalent: "r").target = self
        view.addItem(withTitle: "Back to Start of Page", action: #selector(goHome(_:)), keyEquivalent: "H").target = self
        main.addItem(submenu: view, title: "View")

        let win = NSMenu(title: "Window")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        main.addItem(submenu: win, title: "Window")
        NSApp.windowsMenu = win

        NSApp.mainMenu = main
    }
}

extension NSMenu {
    func addItem(submenu: NSMenu, title: String) {
        let holder = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        holder.submenu = submenu
        addItem(holder)
    }
}

// The program starts on the main thread, which is where the app must run.
MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    app.setActivationPolicy(.regular)
    app.run()
}
