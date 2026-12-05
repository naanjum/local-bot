// JARVIS.app: a native macOS window for the JARVIS daemon.
//  - shows the HUD (served by the daemon on 127.0.0.1) in a WKWebView: no browser involved
//  - does the always-on "Jarvis ..." listening natively with Apple's speech recognition
//  - closing the window hides it; the app keeps listening from the menu bar until you Quit
import Cocoa
import WebKit
import Speech
import AVFoundation

let port = ProcessInfo.processInfo.environment["JARVIS_PORT"] ?? "7777"
let baseURL = URL(string: "http://127.0.0.1:\(port)/")!

// MARK: - Always-on listener
final class Listener: NSObject {
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var silenceTimer: Timer?
    private var cycleTimer: Timer?
    private var lastText = ""
    private var gen = 0                       // identifies the live recognition session; stale callbacks are ignored
    private var restartWork: DispatchWorkItem?
    private(set) var wanted = false
    private(set) var paused = false
    var onText: ((String) -> Void)?
    var onStatus: ((String, Bool) -> Void)?

    func start() {
        wanted = true
        SFSpeechRecognizer.requestAuthorization { status in
            DispatchQueue.main.async {
                guard status == .authorized else {
                    self.wanted = false
                    self.onStatus?("Speech recognition is not allowed. Enable JARVIS in System Settings > Privacy & Security > Speech Recognition.", false)
                    return
                }
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    DispatchQueue.main.async {
                        guard granted else {
                            self.wanted = false
                            self.onStatus?("Microphone is not allowed. Enable JARVIS in System Settings > Privacy & Security > Microphone.", false)
                            return
                        }
                        self.begin()
                    }
                }
            }
        }
    }

    func stop() {
        wanted = false
        teardown()
        onStatus?("Listening is off", false)
    }

    func pause() {
        let pending = lastText.trimmingCharacters(in: .whitespacesAndNewlines)
        paused = true; teardown()
        if !pending.isEmpty { onText?(pending) }
    }
    func resume() { paused = false; if wanted { begin() } }

    private func scheduleBegin(after delay: Double) {
        restartWork?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.begin() }
        restartWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func teardown() {
        gen += 1
        restartWork?.cancel()
        silenceTimer?.invalidate(); cycleTimer?.invalidate()
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
        request?.endAudio(); request = nil
        task?.cancel(); task = nil
        lastText = ""
    }

    private func begin() {
        guard wanted, !paused else { return }
        teardown()
        guard let recognizer = recognizer, recognizer.isAvailable else {
            onStatus?("Speech recognizer unavailable, retrying", false)
            scheduleBegin(after: 3)
            return
        }
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        if recognizer.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
        request = req
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0 else {
            onStatus?("No microphone found", false)
            scheduleBegin(after: 5)
            return
        }
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in req.append(buffer) }
        engine.prepare()
        do { try engine.start() } catch {
            onStatus?("Could not start the microphone: \(error.localizedDescription)", false)
            scheduleBegin(after: 5)
            return
        }
        let session = gen
        task = recognizer.recognitionTask(with: req) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self = self, session == self.gen else { return }   // stale task: ignore
                self.handle(result, error)
            }
        }
        onStatus?("Listening for \u{201C}Jarvis\u{201D}", true)
        // Apple ends a recognition task after about a minute; renew it ourselves, between utterances.
        scheduleCycle()
    }

    private func scheduleCycle() {
        cycleTimer?.invalidate()
        cycleTimer = Timer.scheduledTimer(withTimeInterval: 45, repeats: false) { [weak self] _ in
            guard let self = self else { return }
            // renew only between utterances; if someone is mid-sentence, check again shortly
            if self.lastText.isEmpty { self.flush() } else { self.scheduleCycle() }
        }
    }

    private func handle(_ result: SFSpeechRecognitionResult?, _ error: Error?) {
        if let result = result {
            lastText = result.bestTranscription.formattedString
            silenceTimer?.invalidate()
            // End of an utterance = about a second of silence (what Siri/Alexa do).
            silenceTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: false) { [weak self] _ in self?.flush() }
            if result.isFinal { flush() }
        } else if error != nil {
            scheduleBegin(after: 0.6)
        }
    }

    private func flush() {
        let text = lastText.trimmingCharacters(in: .whitespacesAndNewlines)
        lastText = ""
        if !text.isEmpty { onText?(text) }
        gen += 1                                    // anything still in flight from this session is stale
        if wanted && !paused { scheduleBegin(after: 0.3) }
    }
}

// MARK: - App
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    var web: WKWebView!
    var statusItem: NSStatusItem!
    var listenItem: NSMenuItem!
    let listener = Listener()
    var loaded = false
    var offlinePage = false

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenus()
        let config = WKWebViewConfiguration()
        let controller = WKUserContentController()
        controller.add(self, name: "native")
        controller.addUserScript(WKUserScript(source: "window.NATIVE = true;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        config.userContentController = controller
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1240, height: 800),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "JARVIS"
        window.titlebarAppearsTransparent = true
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(red: 0.008, green: 0.027, blue: 0.05, alpha: 1)
        window.contentView = web
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("JARVISMain")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        listener.onText = { [weak self] text in self?.send("onNativeTranscript", text) }
        listener.onStatus = { [weak self] msg, on in
            self?.listenItem?.state = on ? .on : .off
            self?.send("onNativeStatus", msg, on)
        }
        load()
        listener.start()          // always listening for the wake word, like a smart speaker
        Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in
            if let self = self, !self.loaded { self.load() }
        }
    }

    func load() { web.load(URLRequest(url: baseURL, cachePolicy: .reloadIgnoringLocalCacheData)) }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if offlinePage { offlinePage = false; return }     // the placeholder page must not count as "loaded"
        loaded = true
        listener.resume()                                  // a fresh page starts un-paused
        send("onNativeStatus", listener.wanted ? "Listening for \u{201C}Jarvis\u{201D}" : "Listening is off", listener.wanted)
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let url = action.request.url
        if url == nil || url?.scheme == "about" || (url?.host == "127.0.0.1" && "\(url?.port ?? 0)" == port) {
            decisionHandler(.allow)
        } else {
            if let u = url { NSWorkspace.shared.open(u) }    // never browse the web inside the HUD
            decisionHandler(.cancel)
        }
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { showOffline() }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { showOffline() }
    func showOffline() {
        loaded = false
        offlinePage = true
        web.loadHTMLString("""
        <body style="background:#02070d;color:#22d3ee;font:16px ui-monospace,Menlo,monospace;display:grid;place-items:center;height:100vh;margin:0;text-align:center">
        <div><div style="letter-spacing:.5em;font-size:22px">J.A.R.V.I.S</div><p style="color:#5b7f8f">Waiting for the JARVIS service on port \(port)…<br>Start it with: <b>local_bot start</b></p></div></body>
        """, baseURL: nil)
    }

    // JS -> native
    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.request.url?.host == "127.0.0.1",
              let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        switch cmd {
        case "mic": (body["on"] as? Bool ?? true) ? listener.start() : listener.stop()
        case "pause": listener.pause()
        case "resume": listener.resume()
        default: break
        }
    }

    // native -> JS
    func send(_ fn: String, _ args: Any...) {
        let encoded = args.map { arg -> String in
            if let b = arg as? Bool { return b ? "true" : "false" }
            let data = try? JSONSerialization.data(withJSONObject: [arg], options: [])
            let s = String(data: data ?? Data(), encoding: .utf8) ?? "[null]"
            return String(s.dropFirst().dropLast())
        }.joined(separator: ",")
        web?.evaluateJavaScript("window.\(fn) && window.\(fn)(\(encoded))", completionHandler: nil)
    }

    // Closing the window hides it; JARVIS keeps listening. Quit from the menu to stop the app.
    func windowShouldClose(_ sender: NSWindow) -> Bool { sender.orderOut(nil); return false }
    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows flag: Bool) -> Bool { showWindow(); return true }
    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { false }
    @objc func showWindow() { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
    @objc func toggleListening() { listener.wanted ? listener.stop() : listener.start() }

    func buildMenus() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Show JARVIS", action: #selector(showWindow), keyEquivalent: "j")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit JARVIS", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        NSApp.mainMenu = main

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "◉ JARVIS"
        let menu = NSMenu()
        menu.addItem(withTitle: "Show JARVIS", action: #selector(showWindow), keyEquivalent: "")
        listenItem = NSMenuItem(title: "Listening for \u{201C}Jarvis\u{201D}", action: #selector(toggleListening), keyEquivalent: "")
        menu.addItem(listenItem)
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit JARVIS", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
        statusItem.menu = menu
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
