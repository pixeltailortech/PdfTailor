using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using Microsoft.Win32;
using PdfTailor.Engine;

namespace PdfTailor;

// "個資遮碼" page: masks personal data in PDF, Word and Excel files, one by one or a whole
// folder, and writes a CSV of what was masked where. The engine's "mask" command does each
// file; legacy .doc/.xls go through the installed Office (OfficeConvert) on the way in and out.
public partial class MainWindow
{
    // engine type key, label, on by default
    private static readonly (string Key, string Label, bool On)[] MaskTypes =
    {
        ("name", "姓名", true), ("id", "身分證／居留證", true), ("mobile", "手機", true), ("phone", "市話", true),
        ("email", "Email", true), ("address", "地址", true), ("birthday", "出生日期", true), ("card", "信用卡", true),
        ("bank", "銀行帳號", true), ("passport", "護照號碼", true), ("nhi", "健保卡號", true),
        ("ubn", "統一編號", false), ("plate", "車牌", false),
    };

    private static readonly string[] MaskExts = { ".pdf", ".docx", ".docm", ".xlsx", ".xlsm", ".doc", ".xls" };

    private readonly ObservableCollection<MaskItem> _maskItems = new();
    private readonly Dictionary<string, ToggleButton> _maskChips = new();
    private string? _maskFolder;   // set: folder mode
    private string? _maskLastOutput;
    private int _maskSkipped;      // unsupported files met in the folder

    private void InitMask()
    {
        MaskList.ItemsSource = _maskItems;
        foreach (var (key, label, on) in MaskTypes)
        {
            var chip = new ToggleButton { Content = label, IsChecked = on, Style = (Style)FindResource("MaskChip"), Tag = key };
            chip.Click += (_, _) => UpdateMaskView();
            _maskChips[key] = chip;
            MaskTypePanel.Children.Add(chip);
        }
        _maskItems.CollectionChanged += (_, _) => UpdateMaskView();
        MaskTermsBox.TextChanged += (_, _) => UpdateMaskView();
        UpdateMaskView();
        UpdateRememberedText();
    }

    private void OnNavMask(object sender, RoutedEventArgs e) => SetMode(Mode.Mask);

    private List<string> MaskSelectedTypes() => _maskChips.Where(kv => kv.Value.IsChecked == true).Select(kv => kv.Key).ToList();

    private List<string> MaskTerms() =>
        MaskTermsBox.Text.Split('\n').Select(t => t.Trim()).Where(t => t.Length > 0).Distinct().ToList();

    private void OnMaskTypesAll(object sender, RoutedEventArgs e)
    {
        foreach (var c in _maskChips.Values) c.IsChecked = true;
        UpdateMaskView();
    }

    private void OnMaskTypesDefault(object sender, RoutedEventArgs e)
    {
        foreach (var (key, _, on) in MaskTypes) _maskChips[key].IsChecked = on;
        UpdateMaskView();
    }

    private void OnMaskKeepOriginalToggled(object sender, RoutedEventArgs e)
    {
        if (MaskKeepOriginalBox.IsChecked == true)
            SetStatus("注意：紀錄檔會寫入原始個資，請妥善保管或用完即刪。");
    }

    // ================================================================ choosing
    private static bool IsMaskable(string path) => MaskExts.Contains(Path.GetExtension(path), StringComparer.OrdinalIgnoreCase);

    private void OnMaskPickFiles(object sender, RoutedEventArgs e)
    {
        if (_busy) return;
        var dlg = new OpenFileDialog
        {
            Multiselect = true,
            Title = "選擇要遮碼的文件",
            Filter = "文件 (*.pdf;*.docx;*.doc;*.xlsx;*.xls)|*.pdf;*.docx;*.docm;*.doc;*.xlsx;*.xlsm;*.xls|所有檔案 (*.*)|*.*",
        };
        if (dlg.ShowDialog(this) == true) SetMaskFiles(dlg.FileNames);
    }

    private void OnMaskPickFolder(object sender, RoutedEventArgs e)
    {
        if (_busy) return;
        var dlg = new OpenFolderDialog { Title = "選擇要遮碼的資料夾" };
        if (dlg.ShowDialog(this) == true) SetMaskFolder(dlg.FolderName);
    }

    private void OnMaskRecursiveToggled(object sender, RoutedEventArgs e)
    {
        if (_maskFolder != null && !_busy) SetMaskFolder(_maskFolder);
    }

    /// <summary>Drop on the window while this page shows: one folder → folder mode, otherwise files.</summary>
    private void DropIntoMask(DragEventArgs e)
    {
        if (_busy || !e.Data.GetDataPresent(DataFormats.FileDrop) || e.Data.GetData(DataFormats.FileDrop) is not string[] paths) return;
        if (paths.Length == 1 && Directory.Exists(paths[0])) SetMaskFolder(paths[0]);
        else SetMaskFiles(paths.SelectMany(p => Directory.Exists(p) ? Directory.EnumerateFiles(p) : new[] { p }));
    }

    private void SetMaskFiles(IEnumerable<string> paths)
    {
        _maskFolder = null;
        _maskSkipped = 0;
        _maskItems.Clear();
        foreach (var p in paths.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            if (IsMaskable(p) && !IsOwnOutput(p)) _maskItems.Add(new MaskItem(p, Path.GetDirectoryName(p) ?? ""));
            else _maskSkipped++;
        }
        MaskSourceText.Text = $"單獨檔案：{_maskItems.Count} 個" + (_maskSkipped > 0 ? $"（略過 {_maskSkipped} 個不支援的檔案）" : "");
        if (_maskSkipped > 0 && _maskItems.Count == 0) SetStatus("沒有可處理的文件：支援 PDF、Word（.docx／.doc）、Excel（.xlsx／.xls）。");
    }

    private void SetMaskFolder(string folder)
    {
        _maskFolder = folder;
        _maskSkipped = 0;
        _maskItems.Clear();
        var opt = MaskRecursiveBox.IsChecked == true ? SearchOption.AllDirectories : SearchOption.TopDirectoryOnly;
        List<string> files;
        try { files = Directory.EnumerateFiles(folder, "*", opt).ToList(); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            MessageBox.Show(this, $"無法讀取資料夾：{ex.Message}", "PdfTailor", MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        files.Sort((a, b) => NaturalCompare(Path.GetRelativePath(folder, a), Path.GetRelativePath(folder, b)));
        foreach (var f in files)
        {
            if (Path.GetFileName(f).StartsWith("~$")) continue;   // Office lock files
            if (IsMaskable(f) && !IsOwnOutput(f)) _maskItems.Add(new MaskItem(f, folder));
            else _maskSkipped++;
        }
        MaskSourceText.Text = $"資料夾：{folder}\n共 {_maskItems.Count} 個文件" + (_maskSkipped > 0 ? $"，{_maskSkipped} 個其他檔案不處理（會列在紀錄中）" : "");
    }

    /// <summary>A folder made by an earlier run, picked up again by "包含子資料夾".</summary>
    private static bool IsOwnOutput(string path) =>
        path.Split(Path.DirectorySeparatorChar).Any(seg => seg.EndsWith("_個資遮碼", StringComparison.Ordinal));

    private void OnMaskClear(object sender, RoutedEventArgs e)
    {
        if (_busy) return;
        _maskItems.Clear();
        _maskFolder = null;
        MaskSourceText.Text = "選擇檔案或資料夾，也可以直接拖進來。支援 PDF（含掃描檔）、Word（.docx／.doc）、Excel（.xlsx／.xls）。";
    }

    private void UpdateMaskView()
    {
        if (MaskEmptyHint == null) return;
        MaskEmptyHint.Visibility = _maskItems.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        bool anyType = MaskSelectedTypes().Count > 0 || MaskTermsBox.Text.Trim().Length > 0;
        MaskStartButton.IsEnabled = _maskItems.Count > 0 && anyType && !_busy;
        var date = DateTime.Now.ToString("yyyyMMdd");
        MaskOutputHint.Text = _maskFolder != null
            ? $"輸出：在「{Path.GetFileName(_maskFolder.TrimEnd(Path.DirectorySeparatorChar))}」旁新建資料夾「{date}_{Path.GetFileName(_maskFolder.TrimEnd(Path.DirectorySeparatorChar))}_個資遮碼」，" +
              $"裡面放每個文件的遮碼版（{date}_原檔名）與「遮碼紀錄.csv」（每個文件遮了哪些個資、第幾頁）。"
            : $"輸出：每個檔案旁存一份「{date}_原檔名」的遮碼版，以及「{date}_原檔名_遮碼紀錄.csv」。原始檔不會更動。";
        if (!anyType) MaskOutputHint.Text = "請至少選一種個資類型，或輸入自訂關鍵字。";
    }

    // ================================================================ running
    private async void OnMaskStart(object sender, RoutedEventArgs e)
    {
        if (_busy || _maskItems.Count == 0) return;
        var types = MaskSelectedTypes();
        var terms = MaskTerms();
        if (types.Count == 0 && terms.Count == 0) return;
        bool keep = MaskKeepOriginalBox.IsChecked == true;
        bool ocr = MaskOcrBox.IsChecked == true;
        var date = DateTime.Now.ToString("yyyyMMdd");

        // where everything goes
        string? outRoot = null;
        if (_maskFolder != null)
        {
            var name = Path.GetFileName(_maskFolder.TrimEnd(Path.DirectorySeparatorChar));
            var parent = Path.GetDirectoryName(_maskFolder.TrimEnd(Path.DirectorySeparatorChar)) ?? _maskFolder;
            outRoot = Unique(Path.Combine(parent, $"{date}_{name}_個資遮碼"), isDir: true);
            try { Directory.CreateDirectory(outRoot); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                MessageBox.Show(this, $"無法建立輸出資料夾：{ex.Message}", "PdfTailor", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
        }
        foreach (var it in _maskItems) it.Reset();

        var rows = new List<string[]>();
        var csvFiles = new List<string>();
        int done = 0, failed = 0, total = 0;
        bool cancelled = false;

        // ---- 1. scan: read every file once, collect the possible names ------------------
        var cands = new Dictionary<string, NameCandidate>(StringComparer.Ordinal);
        var others = new Dictionary<string, int>();
        bool scanFinished = false;
        try
        {
            await Run("掃描個資中…", async ct =>
            {
                for (int i = 0; i < _maskItems.Count; i++)
                {
                    ct.ThrowIfCancellationRequested();
                    var it = _maskItems[i];
                    Progress.IsIndeterminate = false;
                    Progress.Value = (double)i / _maskItems.Count;
                    SetStatus($"掃描第 {i + 1} / {_maskItems.Count} 個：{it.Name}…（Esc 取消）");
                    it.State = MaskState.Running;
                    MaskList.ScrollIntoView(it);
                    try
                    {
                        var src = await PrepareSourceAsync(it);
                        var r = (await _engine.CallAsync("maskScan", new JsonObject
                        {
                            ["path"] = src, ["types"] = JsonStrings(types), ["terms"] = JsonStrings(terms),
                            ["ocr"] = ocr ? "auto" : "off", ["quality"] = OcrQuality,
                        }, ct))!.AsObject();
                        foreach (var n in r["names"] as JsonArray ?? new JsonArray())
                        {
                            if (n is null) continue;
                            var c = new NameCandidate(n["name"]!.GetValue<string>(), n["source"]?.GetValue<string>() ?? "",
                                                      n["score"]?.GetValue<double>() ?? 0, n["level"]?.GetValue<string>() ?? "medium");
                            if (!cands.TryGetValue(c.Name, out var old) || c.Rank < old.Rank || c.Rank == old.Rank && c.Score > old.Score)
                                cands[c.Name] = c;
                        }
                        foreach (var kv in r["counts"] as JsonObject ?? new JsonObject())
                            others[kv.Key] = others.GetValueOrDefault(kv.Key) + (kv.Value?.GetValue<int>() ?? 0);
                        it.State = MaskState.Scanned;
                    }
                    catch (EngineException ex) when (ex.Code == "cancelled") { it.State = MaskState.Pending; throw; }
                    catch (OperationCanceledException) { it.State = MaskState.Pending; throw; }
                    catch (Exception ex) when (ex is EngineException or IOException or UnauthorizedAccessException or InvalidOperationException or OfficeConvertException)
                    {
                        it.Fail(ex.Message);
                        failed++;
                        rows.Add(Row(it, "", "", "", "", "", "", keep ? "" : null, "", "失敗：" + ex.Message));
                    }
                }
                scanFinished = true;
            }, showBeam: false);
        }
        catch (OperationCanceledException) { }
        var scannedItems = _maskItems.Where(i => i.State == MaskState.Scanned).ToList();
        if (!scanFinished || scannedItems.Count == 0)
        {
            await EndMaskRun();
            foreach (var it in _maskItems.Where(i => i.State is MaskState.Running or MaskState.Scanned)) it.State = MaskState.Pending;
            RemoveIfEmpty(outRoot);
            if (!scanFinished) SetStatus("已取消，沒有輸出任何檔案。");
            else if (failed > 0) SetStatus($"{failed} 個檔案無法讀取，沒有輸出。");
            return;
        }

        // ---- 2. review the names ------------------------------------------------------
        Dictionary<string, string>? approved = null;
        bool givenOnly = false;
        if (types.Contains("name"))
        {
            var paths = scannedItems.Select(i => i.WorkPath!).ToList();
            foreach (var n in LoadRemembered())
                if (!cands.ContainsKey(n)) cands[n] = new NameCandidate(n, "記住的名單", 1, "remembered");
            try { await FillCounts(paths, cands.Values); }
            catch (EngineException ex) { SetStatus("姓名統計失敗：" + ex.Message); }
            foreach (var k in cands.Where(kv => kv.Value.Level == "remembered" && kv.Value.Count == 0).Select(kv => kv.Key).ToList())
                cands.Remove(k);
            foreach (var c in cands.Values) c.Checked = c.Level is "high" or "remembered" || c.Score >= 0.75;

            if (MaskSkipReviewBox.IsChecked == true)
            {
                approved = cands.Values.Where(c => c.Checked).ToDictionary(c => c.Name, c => c.Source);
            }
            else
            {
                var labels = MaskTypes.ToDictionary(t => t.Key, t => t.Label);
                var intro = $"掃描 {scannedItems.Count} 個檔案，找到 {cands.Count} 個可能的姓名。" +
                              (others.Count > 0 ? "其他個資（會自動遮蓋）：" + string.Join("、", others.Select(kv => $"{labels.GetValueOrDefault(kv.Key, kv.Key)} {kv.Value}")) + "。" : "") +
                              "\n綠色「確定」有欄位、稱謂或表格佐證；黃色是依台灣姓名統計判斷，請看前後文確認。";
                async Task<NameCandidate?> Lookup(string name)
                {
                    var c = new NameCandidate(name, "使用者新增", 1, "manual");
                    try { await FillCounts(paths, new[] { c }); }
                    catch (EngineException ex) { MessageBox.Show(this, ex.Message, "PdfTailor"); return null; }
                    return c;
                }
                var dlg = new MaskReviewWindow(cands.Values, intro, Lookup, _maskFolder ?? "") { Owner = this };
                if (dlg.ShowDialog() != true)
                {
                    await EndMaskRun();
                    foreach (var it in scannedItems) it.State = MaskState.Pending;
                    RemoveIfEmpty(outRoot);
                    SetStatus("已取消，沒有輸出任何檔案。");
                    return;
                }
                approved = dlg.Approved.ToDictionary(c => c.Name, c => c.Source);
                givenOnly = dlg.GivenOnly;
                if (dlg.Remember && approved.Count > 0) SaveRemembered(approved.Keys);
            }
        }

        // ---- 3. write the masked copies ---------------------------------------------------
        try
        {
            await Run("個資遮碼中…", async ct =>
            {
                for (int i = 0; i < scannedItems.Count; i++)
                {
                    ct.ThrowIfCancellationRequested();
                    var it = scannedItems[i];
                    Progress.IsIndeterminate = false;
                    Progress.Value = (double)i / scannedItems.Count;
                    SetStatus($"遮碼第 {i + 1} / {scannedItems.Count} 個：{it.Name}…（Esc 取消）");
                    it.State = MaskState.Running;
                    MaskList.ScrollIntoView(it);

                    var outDir = outRoot == null ? it.Dir : Path.Combine(outRoot, Path.GetDirectoryName(it.Relative) ?? "");
                    var outPath = Unique(Path.Combine(outDir, $"{date}_{it.Name}"), isDir: false);
                    var fileRows = new List<string[]>();
                    try
                    {
                        Directory.CreateDirectory(outDir);
                        var r = await MaskOneAsync(it, outPath, types, terms, ocr, keep, approved, givenOnly, ct);
                        it.Done(outPath, r);
                        total += it.Count;
                        done++;
                        fileRows.AddRange(MaskRows(it, outPath, r, keep));
                    }
                    catch (EngineException ex) when (ex.Code == "cancelled") { it.State = MaskState.Pending; throw; }
                    catch (OperationCanceledException) { it.State = MaskState.Pending; throw; }
                    catch (Exception ex) when (ex is EngineException or IOException or UnauthorizedAccessException or InvalidOperationException or OfficeConvertException)
                    {
                        it.Fail(ex.Message);
                        failed++;
                        fileRows.Add(Row(it, "", "", "", "", "", "", keep ? "" : null, "", "失敗：" + ex.Message));
                    }
                    if (outRoot == null)
                    {
                        // one log per file, beside its masked copy
                        var csv = Unique(Path.Combine(outDir, $"{date}_{Path.GetFileNameWithoutExtension(it.Name)}_遮碼紀錄.csv"), isDir: false);
                        if (it.State == MaskState.Done && WriteCsv(csv, fileRows, keep)) csvFiles.Add(csv);
                    }
                    rows.AddRange(fileRows);
                }
            }, showBeam: false);
        }
        catch (OperationCanceledException) { cancelled = true; }
        finally
        {
            foreach (var it in _maskItems.Where(i => i.State is MaskState.Running or MaskState.Scanned)) it.State = MaskState.Pending;
            if (_maskItems.Any(i => i.State == MaskState.Pending && i.Count < 0)) cancelled = true;
            await EndMaskRun();
            UpdateMaskView();
        }

        string? report = null;
        if (outRoot != null)
        {
            if (_maskSkipped > 0) rows.AddRange(SkippedRows(keep));
            if (cancelled) rows.Add(new[] { "（作業已取消，以下檔案未處理）" });
            foreach (var it in _maskItems.Where(i => i.State == MaskState.Pending))
                rows.Add(Row(it, "", "", "", "", "", "", keep ? "" : null, "", "未處理（已取消）"));
            report = Path.Combine(outRoot, "遮碼紀錄.csv");
            if (!WriteCsv(report, rows, keep)) report = null;
            _maskLastOutput = report ?? outRoot;
        }
        else
        {
            report = csvFiles.LastOrDefault();
            _maskLastOutput = report ?? _maskItems.FirstOrDefault(i => i.OutPath != null)?.OutPath;
        }
        MaskOpenOutButton.IsEnabled = _maskLastOutput != null;

        var summary = $"完成 {done} 個文件，共遮蓋 {total} 處個資" + (failed > 0 ? $"，{failed} 個失敗" : "") + (cancelled ? "（已取消，其餘未處理）" : "") + "。";
        SetStatus(summary);
        if (done > 0 && report != null)
        {
            var detail = summary + "\n原始檔未更動。" + (outRoot != null ? $"\n輸出資料夾：{outRoot}" : "") +
                         (_maskItems.Any(i => i.Warning) ? "\n\n⚠ 部分檔案有需要人工確認的項目，請看紀錄中的「備註」欄。" : "");
            new DoneDialog(report, detail, "遮碼完成") { Owner = this }.ShowDialog();
        }
    }

    /// <summary>The file the engine reads: the original, or for .doc/.xls an Open XML copy made
    /// once through the installed Office and reused by the scan and the masking.</summary>
    private async Task<string> PrepareSourceAsync(MaskItem it)
    {
        if (it.WorkPath != null) return it.WorkPath;
        var ext = Path.GetExtension(it.FullPath).ToLowerInvariant();
        if (ext is not (".doc" or ".xls"))
            return it.WorkPath = it.FullPath;
        var tmp = Path.Combine(Path.GetTempPath(), "PdfTailor", "mask", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tmp);
        it.TempDir = tmp;
        var conv = Path.Combine(tmp, Path.GetFileNameWithoutExtension(it.Name) + (ext == ".doc" ? ".docx" : ".xlsx"));
        SetStatus($"以 Microsoft {(ext == ".doc" ? "Word" : "Excel")} 轉換舊格式：{it.Name}…");
        await OfficeConvert.ToOpenXmlAsync(it.FullPath, conv);
        return it.WorkPath = conv;
    }

    private static JsonArray JsonStrings(IEnumerable<string> items) =>
        new(items.Select(t => (JsonNode)JsonValue.Create(t)!).ToArray());

    private async Task<JsonObject> MaskOneAsync(MaskItem it, string outPath, List<string> types, List<string> terms, bool ocr, bool keep,
                                                Dictionary<string, string>? names, bool givenOnly, CancellationToken ct)
    {
        var ext = Path.GetExtension(it.FullPath).ToLowerInvariant();
        bool legacy = ext is ".doc" or ".xls";
        var src = await PrepareSourceAsync(it);
        var dst = legacy ? Path.Combine(it.TempDir!, "masked" + Path.GetExtension(src)) : outPath;
        var args = new JsonObject
        {
            ["path"] = src, ["out"] = dst, ["ocr"] = ocr ? "auto" : "off", ["keepOriginal"] = keep, ["quality"] = OcrQuality,
            ["types"] = JsonStrings(types), ["terms"] = JsonStrings(terms), ["givenOnly"] = givenOnly,
        };
        if (names != null)
            args["names"] = new JsonArray(names.Select(kv => (JsonNode)new JsonObject { ["name"] = kv.Key, ["source"] = kv.Value }).ToArray());
        var r = (await _engine.CallAsync("mask", args, ct))!.AsObject();
        if (legacy)
        {
            await OfficeConvert.ToLegacyAsync(dst, outPath);
            var note = $"舊格式（{ext}）經 Microsoft Office 轉換後遮碼，再存回 {ext}。";
            if (r["notes"] is JsonArray na) na.Add(note);
            else r["notes"] = new JsonArray(JsonValue.Create(note));
        }
        return r;
    }

    // ---- names: scan results, the review, the remembered list ---------------------------
    private static string RememberedPath => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PdfTailor", "mask-names.txt");

    private static List<string> LoadRemembered()
    {
        try
        {
            return File.Exists(RememberedPath)
                ? File.ReadAllLines(RememberedPath).Select(l => l.Trim()).Where(l => l.Length >= 2).Distinct().ToList()
                : new List<string>();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { return new List<string>(); }
    }

    private void SaveRemembered(IEnumerable<string> names)
    {
        try
        {
            var all = LoadRemembered().Union(names).Distinct().OrderBy(n => n, StringComparer.Ordinal).ToList();
            Directory.CreateDirectory(Path.GetDirectoryName(RememberedPath)!);
            File.WriteAllLines(RememberedPath, all, new UTF8Encoding(true));
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            SetStatus($"姓名清單無法儲存：{ex.Message}");
        }
        UpdateRememberedText();
    }

    private void UpdateRememberedText()
    {
        if (MaskRememberedText == null) return;
        int n = LoadRemembered().Count;
        MaskRememberedText.Text = n == 0 ? "沒有記住的姓名。" : $"已記住 {n} 個姓名，遮碼時會自動帶入。";
        MaskForgetNamesButton.IsEnabled = n > 0;
    }

    private void OnMaskForgetNames(object sender, RoutedEventArgs e)
    {
        var r = MessageBox.Show(this, "要清除這台電腦上記住的姓名清單嗎？", "PdfTailor", MessageBoxButton.YesNo, MessageBoxImage.Question);
        if (r != MessageBoxResult.Yes) return;
        try { File.Delete(RememberedPath); } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { SetStatus(ex.Message); }
        UpdateRememberedText();
    }

    /// <summary>Counts and contexts for every candidate, across all scanned files.</summary>
    private async Task FillCounts(List<string> paths, IEnumerable<NameCandidate> cands)
    {
        var list = cands.ToList();
        if (list.Count == 0 || paths.Count == 0) return;
        var r = (await _engine.CallAsync("maskCount", new JsonObject { ["paths"] = JsonStrings(paths), ["names"] = JsonStrings(list.Select(c => c.Name)) }))!.AsObject();
        var map = r["names"] as JsonObject;
        foreach (var c in list)
        {
            if (map?[c.Name] is not JsonObject n) continue;
            c.Count = n["count"]?.GetValue<int>() ?? 0;
            c.Files = (n["files"] as JsonObject)?.ToDictionary(kv => kv.Key, kv => kv.Value?.GetValue<int>() ?? 0) ?? new();
            c.Contexts = (n["contexts"] as JsonArray ?? new JsonArray()).Where(x => x != null).Select(x => new NameContext(
                x!["path"]?.GetValue<string>() ?? "", x["page"]?.GetValue<string>() ?? "", x["location"]?.GetValue<string>() ?? "",
                x["context"]?.GetValue<string>() ?? "")).ToList();
        }
    }

    private static void RemoveIfEmpty(string? dir)
    {
        try
        {
            if (dir != null && Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }

    /// <summary>The engine drops the text it kept for the review; converted copies are deleted.</summary>
    private async Task EndMaskRun()
    {
        try { await _engine.CallAsync("maskForget"); } catch (EngineException) { /* the engine forgets on exit anyway */ }
        foreach (var it in _maskItems)
        {
            if (it.TempDir != null)
            {
                try { Directory.Delete(it.TempDir, true); } catch { /* temp: best effort */ }
            }
            it.TempDir = null;
            it.WorkPath = null;
        }
    }

    /// <summary>"name.pdf" → "name (2).pdf" when taken; folders the same way.</summary>
    private static string Unique(string path, bool isDir)
    {
        bool Taken(string p) => isDir ? Directory.Exists(p) || File.Exists(p) : File.Exists(p) || Directory.Exists(p);
        if (!Taken(path)) return path;
        var dir = Path.GetDirectoryName(path) ?? "";
        var stem = isDir ? Path.GetFileName(path) : Path.GetFileNameWithoutExtension(path);
        var ext = isDir ? "" : Path.GetExtension(path);
        for (int n = 2; ; n++)
        {
            var p = Path.Combine(dir, $"{stem} ({n}){ext}");
            if (!Taken(p)) return p;
        }
    }

    // ================================================================ the CSV log
    private static readonly string[] CsvHead = { "原始檔案", "遮碼後檔案", "頁碼", "位置", "個資類型", "字數", "前後文（已遮碼）", "原始內容", "偵測方式", "備註" };

    private static readonly Dictionary<string, string> MethodNames = new()
    {
        ["text"] = "文字", ["ocr"] = "OCR 辨識", ["表格欄位"] = "表格欄位", ["form"] = "表單欄位", ["annotation"] = "註解",
        ["metadata"] = "文件資訊", ["link"] = "超連結", ["formula"] = "公式", ["number"] = "數值", ["cache"] = "樞紐快取",
    };

    private string[] Row(MaskItem it, string outPath, string page, string loc, string type, string len, string ctx, string? original, string method, string note)
    {
        var src = _maskFolder != null ? it.Relative : it.FullPath;
        var dst = outPath.Length == 0 ? "" : _maskFolder != null ? Path.GetFileName(outPath) : outPath;
        var row = new List<string> { src, dst, page, loc, type, len, ctx };
        if (original != null) row.Add(original);
        row.Add(method);
        row.Add(note);
        return row.ToArray();
    }

    private IEnumerable<string[]> MaskRows(MaskItem it, string outPath, JsonObject r, bool keep)
    {
        var found = r["found"] as JsonArray ?? new JsonArray();
        if (found.Count == 0)
            yield return Row(it, outPath, "", "", "（未發現個資）", "0", "", keep ? "" : null, "", "已輸出未修改的副本");
        foreach (var f in found)
        {
            if (f is null) continue;
            var method = f["method"]?.GetValue<string>() ?? "";
            yield return Row(it, outPath,
                f["page"]?.GetValue<string>() ?? "", f["location"]?.GetValue<string>() ?? "", f["label"]?.GetValue<string>() ?? "",
                (f["length"]?.GetValue<int>() ?? 0).ToString(), f["context"]?.GetValue<string>() ?? "",
                keep ? f["original"]?.GetValue<string>() ?? "" : null,
                MethodNames.TryGetValue(method, out var m) ? m : method, f["note"]?.GetValue<string>() ?? "");
        }
        foreach (var n in r["notes"] as JsonArray ?? new JsonArray())
            if (n != null) yield return Row(it, outPath, "", "", "（說明）", "", "", keep ? "" : null, "", n.GetValue<string>());
    }

    private IEnumerable<string[]> SkippedRows(bool keep)
    {
        if (_maskFolder == null) yield break;
        foreach (var f in UnsupportedFiles(_maskFolder))
        {
            var row = new List<string> { Path.GetRelativePath(_maskFolder, f), "", "", "", "（未處理）", "", "" };
            if (keep) row.Add("");
            row.Add("");
            row.Add("不支援的格式，未檢查也未複製" + (IsPicture(f) ? "（圖片可用「圖片轉文字」檢查）" : ""));
            yield return row.ToArray();
        }
    }

    private List<string> UnsupportedFiles(string folder)
    {
        var opt = MaskRecursiveBox.IsChecked == true ? SearchOption.AllDirectories : SearchOption.TopDirectoryOnly;
        try
        {
            return Directory.EnumerateFiles(folder, "*", opt)
                .Where(f => !IsMaskable(f) && !IsOwnOutput(f) && !Path.GetFileName(f).StartsWith("~$")).ToList();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { return new List<string>(); }
    }

    private static bool IsPicture(string f) =>
        new[] { ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif", ".webp" }.Contains(Path.GetExtension(f), StringComparer.OrdinalIgnoreCase);

    /// <summary>UTF-8 with BOM and CRLF, so Excel opens it with Chinese intact.</summary>
    private bool WriteCsv(string path, List<string[]> rows, bool keep)
    {
        var head = keep ? CsvHead : CsvHead.Where(h => h != "原始內容").ToArray();
        var sb = new StringBuilder();
        sb.Append(string.Join(",", head.Select(Csv))).Append("\r\n");
        foreach (var r in rows) sb.Append(string.Join(",", r.Select(Csv))).Append("\r\n");
        try
        {
            File.WriteAllText(path, sb.ToString(), new UTF8Encoding(true));
            return true;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            MessageBox.Show(this, $"紀錄檔寫入失敗：{ex.Message}", "PdfTailor", MessageBoxButton.OK, MessageBoxImage.Warning);
            return false;
        }
    }

    private static string Csv(string v)
    {
        v ??= "";
        // a cell starting with = + - @ would run as a formula in Excel
        if (v.Length > 0 && "=+-@".Contains(v[0])) v = "'" + v;
        return v.IndexOfAny(new[] { ',', '"', '\r', '\n' }) >= 0 ? "\"" + v.Replace("\"", "\"\"") + "\"" : v;
    }

    private void OnMaskOpenOutput(object sender, RoutedEventArgs e)
    {
        if (_maskLastOutput == null) return;
        try
        {
            var args = File.Exists(_maskLastOutput) ? $"/select,\"{_maskLastOutput}\"" : $"\"{_maskLastOutput}\"";
            Process.Start(new ProcessStartInfo("explorer.exe", args) { UseShellExecute = true });
        }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "PdfTailor"); }
    }
}

public enum MaskState { Pending, Running, Scanned, Done, Failed }

/// <summary>One document on the masking page.</summary>
public sealed class MaskItem : INotifyPropertyChanged
{
    public MaskItem(string path, string root)
    {
        FullPath = path;
        Name = Path.GetFileName(path);
        Dir = Path.GetDirectoryName(path) ?? "";
        Relative = Path.GetRelativePath(root, path);
        Kind = Path.GetExtension(path).ToLowerInvariant() switch
        {
            ".pdf" => "PDF",
            ".doc" or ".docx" or ".docm" => "W",
            ".xls" or ".xlsx" or ".xlsm" => "X",
            _ => "?",
        };
    }

    public string FullPath { get; }
    public string Name { get; }
    public string Dir { get; }
    public string Relative { get; }
    public string Kind { get; }
    public string? OutPath { get; private set; }
    public string? WorkPath { get; set; }   // what the engine reads (an Open XML copy for .doc/.xls)
    public string? TempDir { get; set; }
    public int Count { get; private set; } = -1;
    public bool Warning { get; private set; }
    private string _detail = "";
    private string? _error;

    public string Sub => OutPath != null ? "→ " + Path.GetFileName(OutPath) : Relative == Name ? Dir : Path.GetDirectoryName(Relative) ?? "";

    private MaskState _state = MaskState.Pending;
    public MaskState State
    {
        get => _state;
        set { _state = value; Changed(); Changed(nameof(StatusLabel)); Changed(nameof(StatusBrush)); }
    }

    public void Reset()
    {
        OutPath = null;
        Count = -1;
        Warning = false;
        _detail = "";
        _error = null;
        State = MaskState.Pending;
        Changed(nameof(Sub));
    }

    public void Done(string outPath, JsonObject r)
    {
        OutPath = outPath;
        Count = r["count"]?.GetValue<int>() ?? 0;
        var found = r["found"] as JsonArray ?? new JsonArray();
        Warning = found.Any(f => (f?["note"]?.GetValue<string>() ?? "").Length > 0) ||
                  (r["notes"] as JsonArray ?? new JsonArray()).Any(n => (n?.GetValue<string>() ?? "").StartsWith("警告"));
        var labels = found.Where(f => f != null).GroupBy(f => f!["label"]?.GetValue<string>() ?? "").Select(g => $"{g.Key} {g.Count()}").ToList();
        _detail = Count == 0 ? "未發現個資" : $"遮蓋 {Count} 處：" + string.Join("、", labels.Take(4)) + (labels.Count > 4 ? "…" : "");
        State = MaskState.Done;
        Changed(nameof(Sub));
    }

    public void Fail(string message)
    {
        _error = message;
        State = MaskState.Failed;
    }

    public string StatusLabel => State switch
    {
        MaskState.Pending => Count < 0 ? "等待處理" : "",
        MaskState.Running => "處理中…",
        MaskState.Scanned => "已掃描，等待確認姓名",
        MaskState.Done => (Warning ? "⚠ " : "") + _detail,
        MaskState.Failed => "失敗：" + _error,
        _ => "",
    };

    private static readonly Brush Muted = Frozen(0x8B, 0x9B, 0xB6), Cyan = Frozen(0x52, 0xE2, 0xFF),
        Green = Frozen(0x65, 0xE6, 0xAD), Amber = Frozen(0xF5, 0xB9, 0x41), Red = Frozen(0xFF, 0x7A, 0x7A);

    private static Brush Frozen(byte r, byte g, byte b)
    {
        var br = new SolidColorBrush(Color.FromRgb(r, g, b));
        br.Freeze();
        return br;
    }

    public Brush StatusBrush => State switch
    {
        MaskState.Running or MaskState.Scanned => Cyan,
        MaskState.Done => Warning ? Amber : Count > 0 ? Green : Muted,
        MaskState.Failed => Red,
        _ => Muted,
    };

    public Brush KindBrush => Kind switch
    {
        "PDF" => Frozen(0xC8, 0x3A, 0x3A),
        "W" => Frozen(0x2B, 0x5C, 0xB8),
        "X" => Frozen(0x1E, 0x7A, 0x45),
        _ => Muted,
    };

    public event PropertyChangedEventHandler? PropertyChanged;
    private void Changed([CallerMemberName] string? name = null) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
