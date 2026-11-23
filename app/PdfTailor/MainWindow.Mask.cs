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
        try
        {
            await Run("個資遮碼中…", async ct =>
            {
                for (int i = 0; i < _maskItems.Count; i++)
                {
                    ct.ThrowIfCancellationRequested();
                    var it = _maskItems[i];
                    Progress.IsIndeterminate = false;
                    Progress.Value = (double)i / _maskItems.Count;
                    SetStatus($"遮碼第 {i + 1} / {_maskItems.Count} 個：{it.Name}…（Esc 取消）");
                    it.State = MaskState.Running;
                    MaskList.ScrollIntoView(it);

                    var outDir = outRoot == null ? it.Dir : Path.Combine(outRoot, Path.GetDirectoryName(it.Relative) ?? "");
                    var outPath = Unique(Path.Combine(outDir, $"{date}_{it.Name}"), isDir: false);
                    var fileRows = new List<string[]>();
                    try
                    {
                        Directory.CreateDirectory(outDir);
                        var r = await MaskOneAsync(it, outPath, types, terms, ocr, keep, ct);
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
            foreach (var it in _maskItems.Where(i => i.State == MaskState.Running)) it.State = MaskState.Pending;
            if (_maskItems.Any(i => i.State == MaskState.Pending && i.Count < 0)) cancelled = true;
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

    private async Task<JsonObject> MaskOneAsync(MaskItem it, string outPath, List<string> types, List<string> terms, bool ocr, bool keep, CancellationToken ct)
    {
        var ext = Path.GetExtension(it.FullPath).ToLowerInvariant();
        bool legacy = ext is ".doc" or ".xls";
        string src = it.FullPath, dst = outPath, tmpIn = "", tmpOut = "";
        if (legacy)
        {
            // through the installed Word/Excel: old binary format → Open XML → masked → old format
            var tmp = Path.Combine(Path.GetTempPath(), "PdfTailor", "mask", Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tmp);
            tmpIn = Path.Combine(tmp, Path.GetFileNameWithoutExtension(it.Name) + (ext == ".doc" ? ".docx" : ".xlsx"));
            tmpOut = Path.Combine(tmp, "masked" + Path.GetExtension(tmpIn));
            SetStatus($"以 Microsoft {(ext == ".doc" ? "Word" : "Excel")} 轉換舊格式：{it.Name}…");
            await OfficeConvert.ToOpenXmlAsync(src, tmpIn);
            src = tmpIn;
            dst = tmpOut;
        }
        try
        {
            var args = new JsonObject
            {
                ["path"] = src, ["out"] = dst, ["ocr"] = ocr ? "auto" : "off", ["keepOriginal"] = keep, ["quality"] = OcrQuality,
                ["types"] = new JsonArray(types.Select(t => (JsonNode)JsonValue.Create(t)!).ToArray()),
                ["terms"] = new JsonArray(terms.Select(t => (JsonNode)JsonValue.Create(t)!).ToArray()),
            };
            var r = (await _engine.CallAsync("mask", args, ct))!.AsObject();
            if (legacy)
            {
                await OfficeConvert.ToLegacyAsync(tmpOut, outPath);
                var note = $"舊格式（{ext}）經 Microsoft Office 轉換後遮碼，再存回 {ext}。";
                if (r["notes"] is JsonArray na) na.Add(note);
                else r["notes"] = new JsonArray(JsonValue.Create(note));
            }
            return r;
        }
        finally
        {
            if (legacy)
            {
                try { Directory.Delete(Path.GetDirectoryName(tmpIn)!, true); } catch { /* temp: best effort */ }
            }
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

public enum MaskState { Pending, Running, Done, Failed }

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
        MaskState.Running => Cyan,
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
