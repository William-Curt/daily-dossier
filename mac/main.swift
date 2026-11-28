// The Vigil for Mac: one window with three pages and a switch in the toolbar.
//
//   Headlines      The Vigil's headline page (with the Claude buttons)
//   Situation Map  monitor-the-situation.com
//   Reading Lists  every reading list Claude has written, by date
//
// Each page loads the first time it is shown and then stays loaded, so
// switching is instant and the map keeps its place. A Mac app can show
// monitor-the-situation.com directly; a web page cannot, because that site
// forbids being shown inside other pages (it sends "X-Frame-Options: DENY").
//
// Build with build_app.sh in this folder.

import Cocoa
import WebKit

let siteURL = URL(string: "https://william-curt.github.io/daily-dossier/")!
let libraryURL = siteURL.appendingPathComponent("library.html")
let mapURL = URL(string: "https://monitor-the-situation.com/")!
let repository = "William-Curt/daily-dossier"   // where GitHub rebuilds the headlines page

/// One page of the app: a web view plus the rules for where its links go.
@MainActor
final class Page: NSObject, WKNavigationDelegate, WKUIDelegate {
    let webView: WKWebView
    let home: URL
    /// Addresses that open inside this page; anything else goes to `openElsewhere`.
    let staysInside: (URL) -> Bool
    /// Where other links go: the reading pane for the headlines, the normal
    /// browser if not set. A ⌘-click always goes to the browser.
    var openElsewhere: ((URL) -> Void)?

    private func openOutside(_ url: URL, _ action: WKNavigationAction) {
        if let openElsewhere, !action.modifierFlags.contains(.command) {
            openElsewhere(url)
        } else {
            NSWorkspace.shared.open(url)
        }
    }

    init(home: URL, staysInside: @escaping (URL) -> Bool, messages: WKScriptMessageHandler? = nil,
         pinchToZoom: Bool = true) {
        let config = WKWebViewConfiguration()
        if let messages {
            // Lets the page's buttons send requests to the app (see Bridge).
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
        // Pinch on the trackpad to zoom smoothly, as in Safari; a two-finger
        // double-tap zooms to the column under your fingers. Off for the map,
        // which uses pinching to zoom the map itself.
        webView.allowsMagnification = pinchToZoom
    }

    /// Pages load the first time they are shown, then stay loaded. A page that
    /// starts loading while hidden gets no chance to draw, and the map site
    /// stays blank if it starts that way.
    private(set) var loaded = false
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
        openOutside(url, action)
        return .cancel
    }

    // Links that ask for a new window (target="_blank": every headline).
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { openOutside(url, action) }
        return nil
    }
}

/// Sends a message to a page's script: window.<function>(<json>).
@MainActor
func tell(_ webView: WKWebView?, _ function: String, _ message: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: message),
          let json = String(data: data, encoding: .utf8) else { return }
    webView?.evaluateJavaScript("window.\(function) && window.\(function)(\(json))")
}

/// Runs a command-line tool and returns its exit status and output (for short outputs).
func runTool(_ path: String, _ arguments: [String]) async -> (status: Int32, output: String) {
    await withCheckedContinuation { done in
        let process = Process()
        process.executableURL = URL(fileURLWithPath: path)
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        process.terminationHandler = { finished in
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            done.resume(returning: (finished.terminationStatus, String(data: data, encoding: .utf8) ?? ""))
        }
        do { try process.run() } catch { done.resume(returning: (-1, error.localizedDescription)) }
    }
}

func lastLine(_ text: String) -> String {
    text.split(separator: "\n").last.map(String.init) ?? text
}

// MARK: - Saved reading lists

/// Every finished reading list is saved as a Markdown file named by its date, in
/// ~/Library/Application Support/The Vigil/Reading lists. The Reading Lists tab
/// shows them; they can also be opened with any text editor.
enum Library {
    static var folder: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("The Vigil", isDirectory: true)
            .appendingPathComponent("Reading lists", isDirectory: true)
    }

    static func save(text: String, model: String, effort: String, built: String) -> Bool {
        let now = Date()
        let name = DateFormatter()
        name.locale = Locale(identifier: "en_US_POSIX")
        name.dateFormat = "yyyy-MM-dd HHmmss"
        let heading = DateFormatter()
        heading.dateStyle = .full
        heading.timeStyle = .short
        let body = "# Reading list, \(heading.string(from: now))\n\n" +
                   "\(modelName(model)), \(effort) effort · from headlines gathered \(built)\n\n" +
                   text + "\n"
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try body.write(to: folder.appendingPathComponent(name.string(from: now) + ".md"), atomically: true, encoding: .utf8)
            return true
        } catch {
            return false
        }
    }

    /// Newest first: id (file name), label (the date), time, title, info line, text.
    static func items() -> [[String: String]] {
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        let parse = DateFormatter()
        parse.locale = Locale(identifier: "en_US_POSIX")
        parse.dateFormat = "yyyy-MM-dd HHmmss"
        let day = DateFormatter(); day.dateStyle = .medium
        let time = DateFormatter(); time.timeStyle = .short
        return files.filter { $0.pathExtension == "md" }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
            .compactMap { file in
                guard let content = try? String(contentsOf: file, encoding: .utf8) else { return nil }
                let id = file.deletingPathExtension().lastPathComponent
                let lines = content.components(separatedBy: "\n")
                let title = lines.first.map { $0.hasPrefix("# ") ? String($0.dropFirst(2)) : $0 } ?? id
                let info = lines.count > 2 ? lines[2] : ""
                let text = lines.dropFirst(4).joined(separator: "\n")
                let date = parse.date(from: id)
                return ["id": id,
                        "label": date.map { day.string(from: $0) } ?? id,
                        "time": date.map { time.string(from: $0) } ?? "",
                        "title": title, "info": info, "text": text]
            }
    }
}

func modelName(_ id: String) -> String {
    ["claude-opus-5-5": "Opus 5.5", "claude-fable-5-2": "Fable 5.2",
     "claude-sonnet-5-5": "Sonnet 5.5", "claude-haiku-5-5": "Haiku 5.5"][id] ?? id
}

// MARK: - Claude buttons

/// Runs the page's two Claude buttons. It fetches the material and instructions
/// the site publishes (ask.json), hands them to the `claude` command-line tool,
/// and passes the answer back to the page piece by piece as window.vigilClaude.
///
/// The tool runs with no tools at all (--tools ""): the material is text from
/// outside websites, and with no tools Claude can only write an answer.
@MainActor
final class ClaudeRunner {
    private weak var webView: WKWebView?
    private var process: Process?
    private var runID = 0
    private var answered = false

    static let tasks: Set<String> = ["summary", "reading"]
    static let models: Set<String> = ["claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5"]
    static let efforts: Set<String> = ["low", "medium", "high", "xhigh", "max"]

    func cancel(id: Int) {
        if id == runID { stop() }
    }

    func stop() {
        if let process, process.isRunning { process.terminate() }
        process = nil
    }

    func start(id: Int, task: String, model: String, effort: String, replyTo webView: WKWebView?) {
        guard Self.tasks.contains(task), Self.models.contains(model), Self.efforts.contains(effort) else { return }
        stop()
        runID = id
        self.webView = webView
        Task { await self.run(id: id, task: task, model: model, effort: effort) }
    }

    private func send(_ message: [String: Any]) { tell(webView, "vigilClaude", message) }
    private func fail(_ id: Int, _ text: String) { send(["id": id, "type": "error", "message": text]) }

    static func findClaude() -> URL? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        for path in ["\(home)/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
        where FileManager.default.isExecutableFile(atPath: path) {
            return URL(fileURLWithPath: path)
        }
        return nil
    }

    private func run(id: Int, task: String, model: String, effort: String) async {
        // 1. The material and instructions, fresh from the site.
        let request = URLRequest(url: siteURL.appendingPathComponent("ask.json"),
                                 cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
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
        let built = (ask["built"] as? String).map {
            $0.replacingOccurrences(of: "T", with: " ").replacingOccurrences(of: "Z", with: " UTC")
        } ?? ""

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
            .appendingPathComponent("Claude", isDirectory: true)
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
                Task { @MainActor in
                    self?.handle(message, id: id, task: task, model: model, effort: effort, built: built)
                }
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
                    self.fail(id, "Claude didn't answer: \(lastLine(stderr).isEmpty ? "exit status \(status)" : lastLine(stderr))")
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

    private func handle(_ message: [String: Any], id: Int, task: String, model: String, effort: String, built: String) {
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
                let saved = task == "reading" && !text.isEmpty
                    && Library.save(text: text, model: model, effort: effort, built: built)
                send(["id": id, "type": "done", "text": text, "model": model, "effort": effort,
                      "built": built, "saved": saved])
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

// MARK: - Refresh

/// "Refresh" on the Headlines page: asks GitHub to rebuild the page now (the
/// same job that runs every 30 minutes), waits for it, then reloads. Uses the
/// gh tool and the GitHub sign-in already on this Mac.
@MainActor
final class Refresher {
    weak var webView: WKWebView?
    private var running = false

    func start() {
        guard !running else { return }
        running = true
        Task {
            await self.refresh()
            self.running = false
        }
    }

    private func say(_ state: String, _ text: String) { tell(webView, "vigilRefresh", ["state": state, "text": text]) }

    private func refresh() async {
        guard let gh = ["/opt/homebrew/bin/gh", "/usr/local/bin/gh"].first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            say("error", "GitHub's gh tool isn't installed, so the app can't ask for fresh headlines.")
            return
        }
        let asked = Date()
        say("working", "Asking GitHub to gather fresh headlines…")
        let start = await runTool(gh, ["workflow", "run", "publish.yml", "-R", repository, "--ref", "main"])
        guard start.status == 0 else {
            say("error", "GitHub didn't start a rebuild: \(lastLine(start.output))")
            return
        }

        // Find the run that request started (it takes GitHub a few seconds to list it).
        let iso = ISO8601DateFormatter()
        var runID: Int?
        for _ in 0..<20 where runID == nil {
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            let list = await runTool(gh, ["run", "list", "-R", repository, "--workflow", "publish.yml",
                                          "--event", "workflow_dispatch", "--limit", "1", "--json", "databaseId,createdAt"])
            if let runs = try? JSONSerialization.jsonObject(with: Data(list.output.utf8)) as? [[String: Any]],
               let newest = runs.first,
               let created = (newest["createdAt"] as? String).flatMap(iso.date(from:)),
               created > asked.addingTimeInterval(-60) {
                runID = newest["databaseId"] as? Int
            }
        }
        guard let runID else {
            say("error", "GitHub's rebuild didn't show up. Try again in a minute.")
            return
        }

        say("working", "Gathering fresh headlines…")
        for _ in 0..<72 {  // up to 6 minutes; a rebuild usually takes about one
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            let view = await runTool(gh, ["run", "view", String(runID), "-R", repository, "--json", "status,conclusion"])
            guard let info = try? JSONSerialization.jsonObject(with: Data(view.output.utf8)) as? [String: Any],
                  info["status"] as? String == "completed" else { continue }
            if info["conclusion"] as? String == "success" {
                try? await Task.sleep(nanoseconds: 3_000_000_000)  // let GitHub Pages serve the new copy
                // The page reloads itself, but not under an answer or video you're reading.
                say("ready", "Fresh headlines ready.")
            } else {
                say("error", "GitHub's rebuild failed (\(info["conclusion"] as? String ?? "unknown")). The page still shows the last good headlines.")
            }
            return
        }
        say("error", "The rebuild is taking longer than usual. It will appear by itself when it finishes.")
    }
}

// MARK: - Player

/// The player, docked in the bottom-right corner of the main window, on top of
/// the pages. It stays put when you switch between Headlines, Situation Map and
/// Reading Lists, so a video or S2's audio keeps playing in context.
///
/// Videos open on YouTube's own page here, not inside the headlines page: a
/// player inside another site's page can't see your YouTube sign-in (Safari's
/// engine keeps sites' sign-ins apart), so it would always show ads. All of the
/// app's pages share one cookie store, so signing in here once is enough.
@MainActor
final class Player: NSObject, WKNavigationDelegate, WKUIDelegate {
    let dock = NSView()
    private let webView: WKWebView
    private let titleLabel = NSTextField(labelWithString: "")
    private var sizeButton: NSButton!
    private var browserButton: NSButton!
    private var videoID: String?
    private var width: NSLayoutConstraint!
    private var height: NSLayoutConstraint!
    private enum Mode { case audio, video, signIn }
    private var mode = Mode.video
    private var large = false
    static let header: CGFloat = 30

    override init() {
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.preferences.isElementFullscreenEnabled = true
        config.applicationNameForUserAgent = "Version/18.0 Safari/605.1.15"
        // On YouTube's page, hide the site's top bar so the video sits at the top of the dock.
        let css = "#masthead-container{display:none!important}ytd-app{--ytd-masthead-height:0px!important}" +
                  "#page-manager{margin-top:0!important}"
        let hideTopBar = "if (location.hostname.endsWith('youtube.com')) {" +
            "var s = document.createElement('style'); s.textContent = \(jsonString(css));" +
            "document.documentElement.appendChild(s); }"
        config.userContentController.addUserScript(
            WKUserScript(source: hideTopBar, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
        webView = WKWebView(frame: .zero, configuration: config)
        super.init()
        webView.navigationDelegate = self
        webView.uiDelegate = self
        build()
    }

    private func build() {
        dock.wantsLayer = true
        dock.layer?.cornerRadius = 10
        dock.layer?.masksToBounds = true
        dock.layer?.borderWidth = 1
        dock.layer?.borderColor = NSColor.separatorColor.cgColor
        dock.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        dock.isHidden = true

        titleLabel.font = .systemFont(ofSize: 11, weight: .semibold)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        sizeButton = symbolButton("arrow.up.left.and.arrow.down.right", "Larger", #selector(toggleSize))
        browserButton = symbolButton("arrow.up.forward.app", "Continue in your browser", #selector(openInBrowser))
        let closeButton = symbolButton("xmark", "Close the player", #selector(closeTapped))
        let bar = NSStackView(views: [titleLabel, browserButton, sizeButton, closeButton])
        bar.orientation = .horizontal
        bar.spacing = 6
        bar.edgeInsets = NSEdgeInsets(top: 0, left: 10, bottom: 0, right: 6)

        for view in [bar, webView] as [NSView] {
            view.translatesAutoresizingMaskIntoConstraints = false
            dock.addSubview(view)
        }
        NSLayoutConstraint.activate([
            bar.topAnchor.constraint(equalTo: dock.topAnchor),
            bar.leadingAnchor.constraint(equalTo: dock.leadingAnchor),
            bar.trailingAnchor.constraint(equalTo: dock.trailingAnchor),
            bar.heightAnchor.constraint(equalToConstant: Self.header),
            webView.topAnchor.constraint(equalTo: bar.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: dock.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: dock.trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: dock.bottomAnchor),
        ])
    }

    private func symbolButton(_ symbol: String, _ help: String, _ action: Selector) -> NSButton {
        let button = NSButton(image: NSImage(systemSymbolName: symbol, accessibilityDescription: help)!,
                              target: self, action: action)
        button.isBordered = false
        button.toolTip = help
        return button
    }

    /// Puts the dock in the window's bottom-right corner, above the pages.
    func attach(to container: NSView) {
        dock.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(dock)   // added last, so it sits on top of the pages
        width = dock.widthAnchor.constraint(equalToConstant: 480)
        height = dock.heightAnchor.constraint(equalToConstant: 300)
        NSLayoutConstraint.activate([
            dock.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),
            dock.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -16),
            width, height,
        ])
    }

    /// Video: 16:9 plus the title strip, small or large. Audio: a slim bar.
    private func resize() {
        switch mode {
        case .audio:
            width.constant = 440; height.constant = Self.header + 62
        case .video:
            let w: CGFloat = large ? 800 : 480
            width.constant = w; height.constant = Self.header + w * 9 / 16
        case .signIn:
            width.constant = 520; height.constant = 620
        }
        sizeButton.isHidden = mode == .audio
        browserButton.isHidden = mode != .video
        sizeButton.image = NSImage(systemSymbolName: large ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                                   accessibilityDescription: large ? "Smaller" : "Larger")
        sizeButton.toolTip = large ? "Smaller" : "Larger"
    }

    private func show(_ mode: Mode, title: String) {
        self.mode = mode
        titleLabel.stringValue = title
        resize()
        dock.isHidden = false
    }

    func play(video id: String, title: String) {
        guard id.range(of: "^[A-Za-z0-9_-]{11}$", options: .regularExpression) != nil,
              let url = URL(string: "https://www.youtube.com/watch?v=\(id)") else { return }
        videoID = id
        show(.video, title: title.isEmpty ? "Video" : title)
        webView.load(URLRequest(url: url))
    }

    /// Sends the video to your normal browser (where you may be signed in to
    /// YouTube) at the second you reached, and closes the dock. A fallback for
    /// when Google won't let you sign in inside the app.
    @objc func openInBrowser() {
        guard let id = videoID else { return }
        let js = "(function(){var v=document.querySelector('video');return v?Math.floor(v.currentTime):0})()"
        webView.evaluateJavaScript(js) { [weak self] result, _ in
            let seconds = (result as? NSNumber)?.intValue ?? 0
            if let url = URL(string: "https://www.youtube.com/watch?v=\(id)" + (seconds > 0 ? "&t=\(seconds)s" : "")) {
                NSWorkspace.shared.open(url)
            }
            MainActor.assumeIsolated { self?.close() }
        }
    }

    func play(audio address: String, title: String) {
        guard let url = URL(string: address), url.scheme == "https" else { return }
        let page = """
        <!doctype html><html><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
        :root { color-scheme: light dark; }
        body { margin: 0; padding: 10px 12px; background: Canvas; }
        audio { width: 100%; }
        </style></head><body>
        <audio id="a" controls autoplay></audio>
        <script>document.getElementById("a").src = \(jsonString(url.absoluteString));</script>
        </body></html>
        """
        show(.audio, title: title.isEmpty ? "S2 Underground · audio" : title + " · audio")
        webView.loadHTMLString(page, baseURL: siteURL)
    }

    func signInToYouTube() {
        let address = "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"
        guard let url = URL(string: address) else { return }
        show(.signIn, title: "Sign in to YouTube")
        webView.load(URLRequest(url: url))
    }

    @objc func toggleSize() {
        large.toggle()
        resize()
    }

    @objc func closeTapped() { close() }

    func close() {
        webView.load(URLRequest(url: URL(string: "about:blank")!))   // stops the sound
        dock.isHidden = true
    }

    // Links that want a new window open in the normal browser.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }
}

/// The reading pane: articles and today's readings open here, on the right of
/// the window above the pages, so you can read without leaving The Vigil and
/// the headlines stay in view on the left. Links inside it stay inside it.
@MainActor
final class SidePanel: NSObject, WKNavigationDelegate, WKUIDelegate {
    let dock = NSView()
    private let webView: WKWebView
    private let titleLabel = NSTextField(labelWithString: "")
    private var backButton: NSButton!
    private var fixedTitle: String?
    private(set) var showingReadings = false
    nonisolated static let readingsURL = URL(string: "https://bible.usccb.org/daily-bible-reading")!

    override init() {
        let config = WKWebViewConfiguration()
        config.applicationNameForUserAgent = "Version/18.0 Safari/605.1.15"
        config.mediaTypesRequiringUserActionForPlayback = .all   // articles don't start playing by themselves
        webView = WKWebView(frame: .zero, configuration: config)
        super.init()
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsMagnification = true                  // pinch to zoom
        webView.allowsBackForwardNavigationGestures = true  // two-finger swipe to go back

        dock.wantsLayer = true
        dock.layer?.cornerRadius = 10
        dock.layer?.masksToBounds = true
        dock.layer?.borderWidth = 1
        dock.layer?.borderColor = NSColor.separatorColor.cgColor
        dock.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        dock.isHidden = true

        titleLabel.font = .systemFont(ofSize: 11, weight: .semibold)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        titleLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        backButton = button("chevron.left", "Back", #selector(goBack))
        let browser = button("arrow.up.forward.app", "Open in your browser", #selector(openInBrowser))
        let close = button("xmark", "Close", #selector(closeTapped))
        let bar = NSStackView(views: [backButton, titleLabel, browser, close])
        bar.orientation = .horizontal
        bar.spacing = 8
        bar.edgeInsets = NSEdgeInsets(top: 0, left: 8, bottom: 0, right: 6)
        for view in [bar, webView] as [NSView] {
            view.translatesAutoresizingMaskIntoConstraints = false
            dock.addSubview(view)
        }
        NSLayoutConstraint.activate([
            bar.topAnchor.constraint(equalTo: dock.topAnchor),
            bar.leadingAnchor.constraint(equalTo: dock.leadingAnchor),
            bar.trailingAnchor.constraint(equalTo: dock.trailingAnchor),
            bar.heightAnchor.constraint(equalToConstant: Player.header),
            webView.topAnchor.constraint(equalTo: bar.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: dock.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: dock.trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: dock.bottomAnchor),
        ])
    }

    private func button(_ symbol: String, _ help: String, _ action: Selector) -> NSButton {
        let b = NSButton(image: NSImage(systemSymbolName: symbol, accessibilityDescription: help)!,
                         target: self, action: action)
        b.isBordered = false
        b.toolTip = help
        return b
    }

    /// About half the window wide (480 to 920 points), full height.
    func attach(to container: NSView) {
        dock.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(dock)
        let share = dock.widthAnchor.constraint(equalTo: container.widthAnchor, multiplier: 0.46)
        share.priority = .defaultHigh
        NSLayoutConstraint.activate([
            dock.topAnchor.constraint(equalTo: container.topAnchor, constant: 12),
            dock.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -12),
            dock.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -16),
            share,
            dock.widthAnchor.constraint(greaterThanOrEqualToConstant: 480),
            dock.widthAnchor.constraint(lessThanOrEqualToConstant: 920),
        ])
    }

    /// Opens an article (or any https page) in the pane.
    func show(_ url: URL, title: String? = nil) {
        guard url.scheme == "https" || url.scheme == "http" else { return }
        fixedTitle = title
        showingReadings = url.host == SidePanel.readingsURL.host
        titleLabel.stringValue = title ?? url.host ?? ""
        backButton.isEnabled = false
        dock.isHidden = false
        webView.load(URLRequest(url: url))
    }

    func showReadings(_ url: URL = SidePanel.readingsURL) {
        guard url.host == SidePanel.readingsURL.host else { return }
        show(url, title: "Daily readings · USCCB")
    }

    var isOpen: Bool { !dock.isHidden }

    @objc func goBack() { webView.goBack() }

    @objc func openInBrowser() {
        if let url = webView.url { NSWorkspace.shared.open(url) }
    }

    @objc func closeTapped() { close() }

    func close() {
        dock.isHidden = true
        showingReadings = false
        webView.load(URLRequest(url: URL(string: "about:blank")!))   // stops anything playing in the article
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        backButton.isEnabled = webView.canGoBack
        if fixedTitle == nil, let title = webView.title, !title.isEmpty {
            titleLabel.stringValue = title
        }
    }

    // A link that wants a new window opens in this pane too; ⌘-click goes to the browser.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard let url = action.request.url else { return nil }
        if action.modifierFlags.contains(.command) {
            NSWorkspace.shared.open(url)
        } else {
            webView.load(URLRequest(url: url))
        }
        return nil
    }
}

/// A Swift string as a JavaScript string literal (JSON encoding escapes it safely).
func jsonString(_ text: String) -> String {
    guard let data = try? JSONSerialization.data(withJSONObject: [text]),
          let array = String(data: data, encoding: .utf8) else { return "\"\"" }
    return String(array.dropFirst().dropLast())   // ["..."] -> "..."
}

// MARK: - Messages from the pages

/// Receives the pages' requests: {kind: "run" | "cancel" | "refresh" | "library" | "library-folder", ...}.
/// Only The Vigil's own pages may ask, never a frame inside them (the ticker, a video).
@MainActor
final class Bridge: NSObject, WKScriptMessageHandler {
    let claude = ClaudeRunner()
    let refresher = Refresher()
    let player = Player()
    let side = SidePanel()

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.host == siteURL.host,
              let body = message.body as? [String: Any],
              let kind = body["kind"] as? String else { return }
        let id = body["id"] as? Int ?? 0
        switch kind {
        case "run":
            claude.start(id: id, task: body["task"] as? String ?? "", model: body["model"] as? String ?? "",
                         effort: body["effort"] as? String ?? "", replyTo: message.webView)
        case "cancel":
            claude.cancel(id: id)
        case "refresh":
            refresher.start()
        case "readings":
            side.showReadings((body["url"] as? String).flatMap(URL.init(string:)) ?? SidePanel.readingsURL)
        case "play":
            let title = body["title"] as? String ?? ""
            if let video = body["video"] as? String {
                player.play(video: video, title: title)
            } else if let audio = body["audio"] as? String {
                player.play(audio: audio, title: title)
            }
        case "library":
            sendLibrary(to: message.webView)
        case "library-folder":
            try? FileManager.default.createDirectory(at: Library.folder, withIntermediateDirectories: true)
            NSWorkspace.shared.open(Library.folder)
        default:
            break
        }
    }

    func sendLibrary(to webView: WKWebView?) {
        tell(webView, "vigilLibrary", ["items": Library.items()])
    }
}

// MARK: - The window

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSToolbarDelegate {
    let bridge = Bridge()
    let names = ["Headlines", "Situation Map", "Reading Lists"]
    var pages: [Page] = []
    var window: NSWindow!
    let switcher = NSSegmentedControl()
    let switchID = NSToolbarItem.Identifier("switch")
    let refreshID = NSToolbarItem.Identifier("refresh")

    func applicationDidFinishLaunching(_ notification: Notification) {
        let onSite: (URL) -> Bool = { $0.host == siteURL.host && $0.path.hasPrefix(siteURL.path) }
        pages = [
            Page(home: siteURL, staysInside: onSite, messages: bridge),
            // The map may send you through a sign-in page on another site, so it keeps everything.
            Page(home: mapURL, staysInside: { _ in true }, pinchToZoom: false),
            Page(home: libraryURL, staysInside: onSite, messages: bridge),
        ]
        bridge.refresher.webView = pages[0].webView
        for (i, page) in pages.enumerated() {   // the text size you chose for each page last time
            let zoom = UserDefaults.standard.double(forKey: "zoom.\(i)")
            if zoom > 0 { page.webView.pageZoom = zoom }
        }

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
        bridge.side.attach(to: holder)     // the reading pane sits above the pages...
        bridge.player.attach(to: holder)   // ...and the player above it, so audio stays in view while you read
        // Headlines and reading-list links open in the reading pane, beside the page.
        for page in [pages[0], pages[2]] {
            page.openElsewhere = { [weak self] url in self?.bridge.side.show(url) }
        }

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
        let page = pages[index]
        let wasLoaded = page.loaded
        page.loadIfNeeded()
        if index == 2 && wasLoaded { bridge.sendLibrary(to: page.webView) }   // pick up lists saved since
        switcher.selectedSegment = index
        window.subtitle = names[index]
        window.makeFirstResponder(page.webView)   // arrow keys and space scroll the page
        UserDefaults.standard.set(index, forKey: "page")
    }

    var current: Int { switcher.selectedSegment }

    @objc func switched(_ sender: NSSegmentedControl) { show(sender.selectedSegment) }
    @objc func showHeadlines(_ sender: Any?) { show(0) }
    @objc func showMap(_ sender: Any?) { show(1) }
    @objc func showLibrary(_ sender: Any?) { show(2) }
    @objc func cycle(_ sender: Any?) { show((current + 1) % pages.count) }
    @objc func reload(_ sender: Any?) { pages[current].webView.reload() }
    @objc func goHome(_ sender: Any?) { pages[current].webView.load(URLRequest(url: pages[current].home)) }

    /// The toolbar's Refresh: fresh headlines on the Headlines page, a reload elsewhere.
    @objc func refresh(_ sender: Any?) {
        switch current {
        case 0: bridge.refresher.start()
        case 2: bridge.sendLibrary(to: pages[2].webView)
        default: pages[current].webView.reload()
        }
    }

    /// ⌘= / ⌘− / ⌘0: a larger or smaller text size for the page you're on; the
    /// page reflows to fit. Remembered for each page.
    private func setZoom(_ zoom: CGFloat) {
        let view = pages[current].webView
        view.pageZoom = min(3, max(0.5, zoom))
        view.setMagnification(1, centeredAt: .zero)   // undo any pinch, so the new size is what you see
        UserDefaults.standard.set(Double(view.pageZoom), forKey: "zoom.\(current)")
    }
    @objc func zoomIn(_ sender: Any?) { setZoom(pages[current].webView.pageZoom * 1.1) }
    @objc func zoomOut(_ sender: Any?) { setZoom(pages[current].webView.pageZoom / 1.1) }
    @objc func actualSize(_ sender: Any?) { setZoom(1) }

    @objc func toggleReadings(_ sender: Any?) {
        if bridge.side.isOpen && bridge.side.showingReadings { bridge.side.close() } else { bridge.side.showReadings() }
    }

    @objc func signInToYouTube(_ sender: Any?) { bridge.player.signInToYouTube() }
    @objc func closePlayer(_ sender: Any?) { bridge.player.close() }

    @objc func gatherFresh(_ sender: Any?) {
        show(0)
        bridge.refresher.start()
    }

    // MARK: toolbar: the switch in the middle, Refresh on the right

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        [.flexibleSpace, switchID, .flexibleSpace, refreshID]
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
        } else if id == refreshID {
            let image = NSImage(systemSymbolName: "arrow.clockwise", accessibilityDescription: nil)!
            let button = NSButton(title: "Refresh", image: image, target: self, action: #selector(refresh(_:)))
            button.imagePosition = .imageLeading
            button.bezelStyle = .texturedRounded
            item.view = button
            item.label = "Refresh"
            item.toolTip = "Headlines: gather fresh headlines now (⇧⌘R). Map: reload it."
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
        view.addItem(withTitle: "Reading Lists", action: #selector(showLibrary(_:)), keyEquivalent: "3").target = self
        view.addItem(withTitle: "Daily Readings", action: #selector(toggleReadings(_:)), keyEquivalent: "d").target = self
        let cycleItem = view.addItem(withTitle: "Next Page", action: #selector(cycle(_:)), keyEquivalent: "\t")
        cycleItem.keyEquivalentModifierMask = [.control]   // ⌃Tab moves to the next page
        cycleItem.target = self
        view.addItem(.separator())
        view.addItem(withTitle: "Gather Fresh Headlines", action: #selector(gatherFresh(_:)), keyEquivalent: "R").target = self
        view.addItem(withTitle: "Reload Page", action: #selector(reload(_:)), keyEquivalent: "r").target = self
        view.addItem(withTitle: "Back to Start of Page", action: #selector(goHome(_:)), keyEquivalent: "H").target = self
        view.addItem(.separator())
        view.addItem(withTitle: "Zoom In", action: #selector(zoomIn(_:)), keyEquivalent: "=").target = self
        view.addItem(withTitle: "Zoom Out", action: #selector(zoomOut(_:)), keyEquivalent: "-").target = self
        view.addItem(withTitle: "Actual Size", action: #selector(actualSize(_:)), keyEquivalent: "0").target = self
        main.addItem(submenu: view, title: "View")

        let playerMenu = NSMenu(title: "Player")
        playerMenu.addItem(withTitle: "Sign in to YouTube…", action: #selector(signInToYouTube(_:)), keyEquivalent: "").target = self
        playerMenu.addItem(withTitle: "Close Player", action: #selector(closePlayer(_:)), keyEquivalent: "").target = self
        main.addItem(submenu: playerMenu, title: "Player")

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
