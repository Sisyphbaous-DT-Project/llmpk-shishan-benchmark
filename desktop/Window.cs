// Windows 窗口仅承载离线界面、文件对话框和剪贴板。评分和网络请求均由同包 Python 处理。
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class Examiner : Form
{
    const string Host = "grader.llmpk.invalid";
    const string Page = "https://" + Host + "/index.html";
    readonly string root = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", ".."));
    readonly WebView2 view = new WebView2 { Dock = DockStyle.Fill };
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 16777216 };
    readonly bool verify;
    readonly Process service = new Process();
    bool quitting, ready;
    int exitCode = 1;

    Examiner(bool smoke)
    {
        verify = smoke;
        Text = "AstrNa 屎山基准 V3 · 阅卷器";
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(249, 250, 244);
        MinimumSize = new Size(840, 640);
        var area = Screen.PrimaryScreen.WorkingArea;
        Size = new Size(Math.Min(1300, area.Width), Math.Min(950, area.Height));
        Controls.Add(view);
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (!quitting && ready && e.CloseReason == CloseReason.UserClosing) {
                e.Cancel = true;
                Send(new { type = "close_requested" });
            }
        };
    }

    void Send(object data)
    {
        if (!quitting) view.CoreWebView2.PostWebMessageAsJson(json.Serialize(data));
    }

    void Stop(int code)
    {
        if (quitting) return;
        quitting = true;
        exitCode = code;
        if (verify) Application.ExitThread();
        else Close();
    }

    void Fail(string reason)
    {
        if (quitting) return;
        if (!verify) MessageBox.Show(this, reason, "屎山基准 V3", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        else Console.Error.WriteLine(reason);
        Stop(1);
    }

    void StartService()
    {
        var encoding = new UTF8Encoding(false);
        service.StartInfo = new ProcessStartInfo(Path.Combine(root, @"runtime\python\python.exe"),
            "-I -B -X utf8 -u app.py --bridge" + (verify ? " --verify" : "")) {
            WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = encoding, StandardErrorEncoding = encoding
        };
        var errors = new StringBuilder();
        service.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) {
            if (e.Data != null && errors.Length < 1600) errors.AppendLine(e.Data);
        };
        service.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) {
            if (quitting || !IsHandleCreated) return;
            try {
                BeginInvoke((Action)delegate {
                    if (quitting) return;
                    if (e.Data == null) {
                        Fail("阅卷服务已退出。请确认解压了完整的便携包。\n" + errors);
                        return;
                    }
                    view.CoreWebView2.PostWebMessageAsJson(e.Data);
                });
            } catch (InvalidOperationException) { }
        };
        service.Start();
        service.BeginOutputReadLine();
        service.BeginErrorReadLine();
    }

    void Receive(object sender, CoreWebView2WebMessageReceivedEventArgs ev)
    {
        if (ev.Source != Page || quitting) return;
        try {
            var line = ev.WebMessageAsJson;
            var message = json.Deserialize<System.Collections.Generic.Dictionary<string, object>>(line);
            string type = (string)message["type"];
            if (type == "ready") {
                ready = true;
                if (verify) Stop(0);
                else {
                    var args = Environment.GetCommandLineArgs();
                    int index = Array.IndexOf(args, "--report");
                    if (index >= 0 && index + 1 < args.Length)
                        Write(new { type = "open", path = args[index + 1] });
                }
            } else if (type == "quit") {
                Stop(0);
            } else if ((type == "pick_folder" || type == "pick_legacy") && !verify) {
                bool legacy = type == "pick_legacy";
                using (var dialog = new FolderBrowserDialog {
                    Description = legacy ? "选择含 reports 的 V2 或 V2.5 阅卷器目录" : "选择含 AstrNa 和 AstrBot 的答卷目录",
                    ShowNewFolderButton = false,
                    SelectedPath = legacy ? Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar)) : (string)message["folder"]
                }) {
                    if (dialog.ShowDialog(this) == DialogResult.OK) {
                        if (legacy) Write(new { type = "migrate", folder = dialog.SelectedPath });
                        else Send(new { type = "folder", folder = dialog.SelectedPath });
                    }
                }
            } else if (type == "pick_report" && !verify) {
                using (var dialog = new OpenFileDialog { Filter = "阅卷报告 (*.json)|*.json", Title = "打开阅卷报告" }) {
                    if (dialog.ShowDialog(this) == DialogResult.OK)
                        Write(new { type = "open", path = dialog.FileName });
                }
            } else if (type == "save_csv" && !verify) {
                using (var dialog = new SaveFileDialog { Filter = "CSV 成绩 (*.csv)|*.csv",
                        FileName = "AstrNa-逐题成绩.csv", OverwritePrompt = true }) {
                    if (dialog.ShowDialog(this) == DialogResult.OK)
                        Write(new { type = "export", path = dialog.FileName,
                                    legacy = message.ContainsKey("legacy") && (bool)message["legacy"] });
                }
            } else if (type == "copy" && !verify) {
                Clipboard.SetText((string)message["text"]);
                bool link = message.ContainsKey("kind") && (string)message["kind"] == "download";
                Send(new { type = "notice", text = link ? "已复制下载链接" : "已复制作答提示词" });
            } else {
                Write(message);
            }
        } catch (Exception error) {
            Send(new { type = "error", text = error.Message });
        }
    }

    // 使用 UTF-8 JSON 行，保留中文、空格与换行。
    void Write(object message)
    {
        byte[] data = Encoding.UTF8.GetBytes(json.Serialize(message) + "\n");
        service.StandardInput.BaseStream.Write(data, 0, data.Length);
        service.StandardInput.BaseStream.Flush();
    }

    async void Init()
    {
        try {
            string cache = verify ? Path.Combine(Path.GetTempPath(), "LLMPK-Grader-Verify")
                : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LLMPK", "WebView");
            var env = await CoreWebView2Environment.CreateAsync(null, cache);
            await view.EnsureCoreWebView2Async(env);
            var core = view.CoreWebView2;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreBrowserAcceleratorKeysEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            view.AllowExternalDrop = false;
            core.SetVirtualHostNameToFolderMapping(Host, Path.Combine(root, "interface"),
                                                   CoreWebView2HostResourceAccessKind.Deny);
            core.NavigationStarting += (s, e) => { e.Cancel = e.Uri != Page; };
            core.NewWindowRequested += (s, e) => { e.Handled = true; };
            core.NavigationCompleted += (s, e) => { if (!e.IsSuccess) Fail("本地界面加载失败 " + e.WebErrorStatus); };
            core.WebMessageReceived += Receive;
            StartService();
            core.Navigate(Page);
        } catch (WebView2RuntimeNotFoundException) {
            Fail("未找到 Microsoft Edge WebView2 运行时。请安装后重新启动阅卷器。");
        } catch (Exception error) { Fail(error.Message); }
    }

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool smoke = Array.IndexOf(args, "--verify") >= 0;
        using (var icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath))
        using (var window = new Examiner(smoke) { Icon = icon }) {
            if (smoke) {
                // 仅验证本地渲染与进程通信，不显示窗口，也不访问 LLMPK。
                var handle = window.Handle;
                var timer = new Timer { Interval = 30000 };
                timer.Tick += delegate { timer.Stop(); window.Stop(2); };
                timer.Start();
                window.BeginInvoke((Action)window.Init);
                Application.Run();
                timer.Dispose();
            } else {
                window.Shown += delegate { window.Init(); };
                Application.Run(window);
            }
            if (window.service.StartInfo.RedirectStandardInput) {
                try { window.service.StandardInput.Close(); window.service.WaitForExit(3500); }
                catch (InvalidOperationException) { }
                catch (IOException) { }
            }
            window.service.Dispose();
            return window.exitCode;
        }
    }
}
