import Cocoa
import Foundation
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    private var statusItem: NSStatusItem!
    private var statusMenuItem: NSMenuItem!
    private var authMenuItem: NSMenuItem!
    private var loginLaunchItem: NSMenuItem!
    private var mainWindow: NSWindow?
    private var webView: WKWebView?
    private var serverProcess: Process?
    private var pollTimer: Timer?
    private var isQuitting = false

    private let port: Int = Int(ProcessInfo.processInfo.environment["BTQ_V2_PORT"] ?? "8790") ?? 8790
    private let activateNotificationName = Notification.Name("com.folio.shengjian.activateWindow")
    private let launchAgentLabel = "com.folio.shengjian.app"

    private var launchAgentURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/\(launchAgentLabel).plist")
    }

    private var projectRoot: URL {
        let resolvedBundle = Bundle.main.bundleURL.resolvingSymlinksInPath()
        let parent = resolvedBundle.deletingLastPathComponent()
        if FileManager.default.fileExists(atPath: parent.appendingPathComponent("btq_v2").path) {
            return parent
        }
        if let envRoot = ProcessInfo.processInfo.environment["FOLIO_ROOT"], !envRoot.isEmpty {
            return URL(fileURLWithPath: envRoot)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Folio")
    }

    private var pidFileURL: URL {
        projectRoot.appendingPathComponent("runtime/backend.pid")
    }

    private var dashboardURL: URL {
        URL(string: "http://127.0.0.1:\(port)/")!
    }

    private var healthURL: URL {
        URL(string: "http://127.0.0.1:\(port)/api/health")!
    }

    // MARK: - Lifecycle
    func applicationDidFinishLaunching(_ notification: Notification) {
        DistributedNotificationCenter.default().addObserver(
            self,
            selector: #selector(handleExternalActivate),
            name: activateNotificationName,
            object: nil
        )
        setupMainMenu()
        setupMenuBar()
        startFreshBackend(showWindowWhenReady: true)
        pollTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            self?.refreshHealth()
        }
    }

    @objc private func handleExternalActivate() {
        DispatchQueue.main.async { [weak self] in
            self?.showMainWindow()
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        isQuitting = true
        stopAllBackendProcesses()
    }

    // MARK: - Standard macOS Menus (Enables Cmd+C/V/A/Z/W/R/Q inside WKWebView)
    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // App menu
        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu(title: "声笺")
        appMenu.addItem(withTitle: "打开声笺窗口", action: #selector(showMainWindow), keyEquivalent: "o")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏声笺", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        let quitItem = NSMenuItem(title: "退出声笺", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        appMenu.addItem(quitItem)
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        // Edit menu (critical for copy/paste/select-all in WebView inputs)
        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        // View menu
        let viewMenuItem = NSMenuItem()
        let viewMenu = NSMenu(title: "视图")
        let reloadItem = NSMenuItem(title: "刷新页面", action: #selector(reloadWebView), keyEquivalent: "r")
        reloadItem.target = self
        viewMenu.addItem(reloadItem)
        let browserItem = NSMenuItem(title: "在浏览器中打开", action: #selector(openInBrowser), keyEquivalent: "b")
        browserItem.target = self
        viewMenu.addItem(browserItem)
        viewMenuItem.submenu = viewMenu
        mainMenu.addItem(viewMenuItem)

        // Window menu
        let windowMenuItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        let closeItem = NSMenuItem(title: "关闭窗口（退回托盘）", action: #selector(hideMainWindow), keyEquivalent: "w")
        closeItem.target = self
        windowMenu.addItem(closeItem)
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenuItem.submenu = windowMenu
        mainMenu.addItem(windowMenuItem)

        NSApp.mainMenu = mainMenu
    }

    // MARK: - Menu Bar Tray
    private func setupMenuBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = statusItem.button {
            if let img = NSImage(systemSymbolName: "waveform", accessibilityDescription: "声笺 Folio") {
                img.isTemplate = true
                button.image = img
            } else {
                button.title = "声笺"
            }
            button.toolTip = "声笺 · Folio — 本地音视频文稿工作台"
        }

        let menu = NSMenu()

        statusMenuItem = NSMenuItem(title: "状态：启动中...", action: nil, keyEquivalent: "")
        statusMenuItem.isEnabled = false
        menu.addItem(statusMenuItem)

        authMenuItem = NSMenuItem(title: "听悟连接：检测中...", action: nil, keyEquivalent: "")
        authMenuItem.isEnabled = false
        menu.addItem(authMenuItem)

        menu.addItem(.separator())

        let showWindowItem = NSMenuItem(title: "打开声笺窗口", action: #selector(showMainWindow), keyEquivalent: "o")
        showWindowItem.target = self
        menu.addItem(showWindowItem)

        let browserItem = NSMenuItem(title: "在浏览器中打开", action: #selector(openInBrowser), keyEquivalent: "")
        browserItem.target = self
        menu.addItem(browserItem)

        let outputItem = NSMenuItem(title: "打开输出文稿目录", action: #selector(openOutputDir), keyEquivalent: "f")
        outputItem.target = self
        menu.addItem(outputItem)

        let logItem = NSMenuItem(title: "查看服务日志", action: #selector(openLogFile), keyEquivalent: "l")
        logItem.target = self
        menu.addItem(logItem)

        menu.addItem(.separator())

        loginLaunchItem = NSMenuItem(title: "登录时自动启动", action: #selector(toggleLaunchAtLogin), keyEquivalent: "")
        loginLaunchItem.target = self
        loginLaunchItem.state = isLaunchAtLoginEnabled() ? .on : .off
        menu.addItem(loginLaunchItem)

        let restartItem = NSMenuItem(title: "重启本地引擎", action: #selector(restartBackend), keyEquivalent: "")
        restartItem.target = self
        menu.addItem(restartItem)

        let quitItem = NSMenuItem(title: "完全退出声笺", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
    }

    // MARK: - Native WKWebView Window
    private func ensureMainWindow() {
        if mainWindow != nil { return }

        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "btqCopy")
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")

        let wv = WKWebView(frame: .zero, configuration: config)
        wv.uiDelegate = self
        wv.navigationDelegate = self
        wv.allowsBackForwardNavigationGestures = false
        self.webView = wv

        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1340, height: 860),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        win.title = "声笺 · Folio"
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        win.isMovableByWindowBackground = true
        win.backgroundColor = NSColor(calibratedRed: 0.937, green: 0.918, blue: 0.878, alpha: 1.0)
        win.minSize = NSSize(width: 960, height: 640)
        win.isReleasedWhenClosed = false
        win.delegate = self
        win.contentView = wv
        win.center()
        win.setFrameAutosaveName("ShengJianFolioMainWindow")
        self.mainWindow = win
    }

    @objc private func showMainWindow() {
        ensureMainWindow()
        NSApp.setActivationPolicy(.regular)
        if let wv = webView, wv.url == nil {
            wv.load(URLRequest(url: dashboardURL))
        }
        mainWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func hideMainWindow() {
        mainWindow?.orderOut(nil)
        NSApp.setActivationPolicy(.accessory)
    }

    @objc private func reloadWebView() {
        if let wv = webView {
            if wv.url == nil {
                wv.load(URLRequest(url: dashboardURL))
            } else {
                wv.reload()
            }
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if isQuitting { return true }
        // Hide to menu bar tray instead of killing the background engine
        hideMainWindow()
        return false
    }

    // MARK: - WKScriptMessageHandler (Reliable Native Clipboard Copy)
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "btqCopy", let text = message.body as? String {
            let pb = NSPasteboard.general
            pb.clearContents()
            pb.setString(text, forType: .string)
        }
    }

    // MARK: - WKUIDelegate (Native File Picker + External Links)
    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.begin { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if let url = navigationAction.request.url,
           let host = url.host,
           host != "127.0.0.1" && host != "localhost" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    // MARK: - Process Supervision (Clean Fast Termination)
    private func startFreshBackend(showWindowWhenReady: Bool) {
        stopAllBackendProcesses()
        startManagedBackend()
        waitUntilHealthy(attempts: 30, showWindowWhenReady: showWindowWhenReady)
    }

    private func startManagedBackend() {
        let venvPython = projectRoot.appendingPathComponent(".venv/bin/python")
        let executable = FileManager.default.isExecutableFile(atPath: venvPython.path)
            ? venvPython
            : URL(fileURLWithPath: "/usr/bin/env")

        let runtimeDir = projectRoot.appendingPathComponent("runtime")
        try? FileManager.default.createDirectory(at: runtimeDir, withIntermediateDirectories: true)
        let logURL = runtimeDir.appendingPathComponent("server.log")
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }

        let proc = Process()
        proc.currentDirectoryURL = projectRoot
        proc.executableURL = executable
        proc.arguments = executable == venvPython
            ? ["-m", "btq_v2", "\(port)"]
            : ["python3", "-m", "btq_v2", "\(port)"]

        var env = ProcessInfo.processInfo.environment
        let extraPath = "/opt/homebrew/bin:/usr/local/bin"
        env["PATH"] = "\(extraPath):\(env["PATH"] ?? "/usr/bin:/bin")"
        proc.environment = env

        if let fh = try? FileHandle(forWritingTo: logURL) {
            fh.seekToEndOfFile()
            proc.standardOutput = fh
            proc.standardError = fh
        }

        do {
            try proc.run()
            self.serverProcess = proc
            try? "\(proc.processIdentifier)\n".write(to: pidFileURL, atomically: true, encoding: .utf8)
        } catch {
            DispatchQueue.main.async {
                self.statusMenuItem.title = "状态：启动失败 (\(error.localizedDescription))"
            }
        }
    }

    private func terminatePid(_ pid: pid_t) {
        guard pid > 0 else { return }
        kill(pid, SIGTERM)
        let deadline = Date().addingTimeInterval(1.5)
        while Date() < deadline {
            if kill(pid, 0) != 0 { return }
            Thread.sleep(forTimeInterval: 0.08)
        }
        kill(pid, SIGKILL)
    }

    private func stopAllBackendProcesses() {
        if let proc = serverProcess {
            let pid = proc.processIdentifier
            if proc.isRunning {
                terminatePid(pid)
                proc.waitUntilExit()
            }
            serverProcess = nil
        }

        if let rawPid = try? String(contentsOf: pidFileURL, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           let pid = Int32(rawPid) {
            terminatePid(pid)
            try? FileManager.default.removeItem(at: pidFileURL)
        }

        // Also sweep any stray btq_v2 listener still holding our port
        let finder = Process()
        finder.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        finder.arguments = ["-ti", "tcp:\(port)", "-sTCP:LISTEN"]
        let pipe = Pipe()
        finder.standardOutput = pipe
        finder.standardError = FileHandle.nullDevice
        if (try? finder.run()) != nil {
            finder.waitUntilExit()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            if let output = String(data: data, encoding: .utf8) {
                for line in output.split(whereSeparator: \.isNewline) {
                    if let pid = Int32(line.trimmingCharacters(in: .whitespaces)) {
                        terminatePid(pid)
                    }
                }
            }
        }
    }

    private func waitUntilHealthy(attempts: Int, showWindowWhenReady: Bool) {
        if attempts <= 0 {
            DispatchQueue.main.async {
                self.statusMenuItem.title = "状态：引擎启动超时（请查看日志）"
            }
            return
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.3) { [weak self] in
            guard let self else { return }
            self.checkHealth { alive, _ in
                if alive {
                    self.refreshHealth()
                    if showWindowWhenReady {
                        self.showMainWindow()
                        self.webView?.load(URLRequest(url: self.dashboardURL))
                    } else if self.mainWindow?.isVisible == true {
                        self.webView?.load(URLRequest(url: self.dashboardURL))
                    }
                } else {
                    self.waitUntilHealthy(attempts: attempts - 1, showWindowWhenReady: showWindowWhenReady)
                }
            }
        }
    }

    private func checkHealth(completion: @escaping (Bool, [String: Any]?) -> Void) {
        var req = URLRequest(url: healthURL)
        req.timeoutInterval = 1.5
        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:] // Never proxy 127.0.0.1
        URLSession(configuration: cfg).dataTask(with: req) { data, resp, _ in
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                DispatchQueue.main.async { completion(false, nil) }
                return
            }
            DispatchQueue.main.async { completion(true, obj) }
        }.resume()
    }

    private func refreshHealth() {
        checkHealth { [weak self] alive, data in
            guard let self else { return }
            guard alive, let data else {
                self.statusMenuItem.title = "状态：离线"
                return
            }
            let summary = data["summary"] as? [String: Any] ?? [:]
            let done = summary["done_count"] as? Int ?? 0
            let total = summary["item_count"] as? Int ?? 0
            let activeJobs = summary["active_jobs"] as? Int ?? 0
            let tingwuOk = data["tingwu_connected"] as? Bool ?? false
            let daysLeft = data["tingwu_days_left"] as? Int

            if activeJobs > 0 {
                self.statusMenuItem.title = "状态：运行中 · 正在处理 \(activeJobs) 个任务"
                self.statusItem.button?.title = " \(activeJobs)"
            } else {
                self.statusMenuItem.title = "状态：运行中 · \(done)/\(total) 篇文稿"
                self.statusItem.button?.title = ""
            }
            if !tingwuOk {
                self.authMenuItem.title = "听悟连接：未连接"
            } else if let d = daysLeft, d <= 3 {
                self.authMenuItem.title = d <= 0 ? "听悟连接：已到期（请续期）" : "听悟连接：剩 \(d) 天到期"
            } else {
                self.authMenuItem.title = "听悟连接：已就绪"
            }
        }
    }

    // MARK: - Launch at Login (macOS LaunchAgent)
    private func isLaunchAtLoginEnabled() -> Bool {
        FileManager.default.fileExists(atPath: launchAgentURL.path)
    }

    @objc private func toggleLaunchAtLogin() {
        let fm = FileManager.default
        if isLaunchAtLoginEnabled() {
            try? fm.removeItem(at: launchAgentURL)
            loginLaunchItem.state = .off
            return
        }
        let dir = launchAgentURL.deletingLastPathComponent()
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        let appPath = FileManager.default.fileExists(atPath: "/Applications/声笺.app")
            ? "/Applications/声笺.app"
            : Bundle.main.bundleURL.resolvingSymlinksInPath().path
        let plist: [String: Any] = [
            "Label": launchAgentLabel,
            "ProgramArguments": ["/usr/bin/open", "-a", appPath],
            "RunAtLoad": true,
            "KeepAlive": false,
        ]
        if let data = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) {
            try? data.write(to: launchAgentURL, options: .atomic)
            loginLaunchItem.state = .on
        }
    }

    // MARK: - Actions
    @objc private func openInBrowser() {
        NSWorkspace.shared.open(dashboardURL)
    }

    @objc private func openOutputDir() {
        let outDir = projectRoot.appendingPathComponent("output")
        try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(outDir)
    }

    @objc private func openLogFile() {
        let logURL = projectRoot.appendingPathComponent("runtime/server.log")
        NSWorkspace.shared.open(logURL)
    }

    @objc private func restartBackend() {
        statusMenuItem.title = "状态：正在重启..."
        startFreshBackend(showWindowWhenReady: false)
    }

    @objc private func quitApp() {
        isQuitting = true
        stopAllBackendProcesses()
        NSApp.terminate(nil)
    }
}

// Single-instance guard: activate existing 声笺 window instead of spawning a duplicate tray icon
if let bundleId = Bundle.main.bundleIdentifier {
    let others = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId)
        .filter { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
    if let existing = others.first {
        DistributedNotificationCenter.default().post(
            name: Notification.Name("com.folio.shengjian.activateWindow"),
            object: nil
        )
        existing.activate(options: .activateIgnoringOtherApps)
        exit(0)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
