using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Win32;
using SheetTailor.Models;
using SheetTailor.Services;
using Tailor.Shared;

namespace SheetTailor;

/// <summary>Taking the table out: the clipboard for Excel, an .xlsx file or a CSV file.</summary>
public partial class MainWindow
{
    private bool _writing; // while a table is being copied or written

    /// <summary>"keep": ROC dates stay as written; "ad": they become western dates.</summary>
    private string Roc => RocBox.IsChecked == true ? "ad" : "keep";

    private async void OnRoc(object sender, RoutedEventArgs e)
    {
        CommitTyping(true);
        _changing = true;
        UpdateState();
        try
        {
            var done = true;
            foreach (var doc in _docs.ToList()) done &= await Normalise(doc);
            if (done) SetStatus(Roc == "ad" ? "民國年日期已轉成西元。" : "民國年日期照原樣保留。");
        }
        finally
        {
            _changing = false;
            UpdateState();
            FocusTable();
        }
    }

    private static JsonArray TablesJson(IEnumerable<SheetDoc> docs) =>
        new(docs.Select(doc => (JsonNode?)doc.Json.DeepClone()).ToArray());

    private async void OnCopy(object sender, RoutedEventArgs e)
    {
        var doc = _doc;
        if (doc == null || _scan != null || _writing) return;
        CommitTyping(true);
        _writing = true;
        UpdateState();
        try
        {
            await Normalise(doc);
            var version = doc.Version;
            var args = new JsonObject
            {
                ["tables"] = TablesJson(new[] { doc }),
                ["format"] = "tsv",
                ["rocDate"] = Roc,
            };
            if (_mask.Request() is { } mask) args["mask"] = mask;
            var result = await _engine.CallAsync("tableExport", args);
            var tsv = CellView.Str(result?["tsv"]);
            var html = CellView.Str(result?["html"]);
            if (!ExcelClipboard.Set(tsv, html))
            {
                SetStatus("剪貼簿正被其他程式使用，請再按一次「一鍵複製到 Excel」。");
                return;
            }
            // a change made meanwhile is not on the clipboard
            if (doc.Version == version) _uncopied.Remove(doc);
            var left = doc.PendingCount;
            var about = new List<string>();
            if (result?["masked"] != null) about.Add($"個資已遮 {CellView.Number(result["masked"])} 處");
            if (left > 0) about.Add($"其中 {left} 格辨識有疑慮");
            SetStatus(about.Count > 0
                ? $"已複製到剪貼簿（{string.Join("；", about)}）。到 Excel 按 Ctrl+V。"
                : "已複製到剪貼簿。到 Excel 按 Ctrl+V。");
        }
        catch (EngineException ex)
        {
            SetStatus("複製失敗。");
            Tell(ex.Message, MessageBoxImage.Warning);
        }
        finally
        {
            _writing = false;
            UpdateState();
        }
    }

    private async void OnXlsx(object sender, RoutedEventArgs e) => await Export("xlsx");

    private async void OnCsv(object sender, RoutedEventArgs e) => await Export("csv");

    /// <summary>An .xlsx file holds every table found (a sheet each); a CSV file the one on screen.</summary>
    private async Task Export(string format)
    {
        var doc = _doc;
        if (doc == null || _scan != null || _writing) return;
        CommitTyping(true);
        var docs = format == "xlsx" ? _docs.ToList() : new List<SheetDoc> { doc };
        var source = CellView.Str(doc.Json["source"]?["path"]);
        var (folder, name) = OutputName(source);
        if (doc.Paged) name = $"{DateTime.Now:yyyyMMdd}_合併表";
        var dialog = new SaveFileDialog
        {
            Title = format == "xlsx" ? "輸出 xlsx" : "輸出 CSV",
            Filter = format == "xlsx" ? "Excel 活頁簿|*.xlsx" : "CSV（UTF-8）|*.csv",
            DefaultExt = "." + format,
            AddExtension = true,
            FileName = $"{name}.{format}",
            InitialDirectory = folder,
        };
        if (dialog.ShowDialog(this) != true) return;
        var path = dialog.FileName;
        if (source.Length > 0 && SamePath(path, source))
        {
            Tell("不能覆蓋原始檔案，請換一個檔名。", MessageBoxImage.Warning);
            return;
        }

        _writing = true;
        UpdateState();
        try
        {
            SetStatus("正在輸出…");
            foreach (var each in docs) await Normalise(each);
            var versions = docs.Select(d => d.Version).ToList();
            var args = new JsonObject
            {
                ["tables"] = TablesJson(docs),
                ["format"] = format,
                ["out"] = path,
                ["rocDate"] = Roc,
            };
            if (format == "xlsx" && SourceBox.IsChecked == true && docs.Any(d => d.Paged))
                args["sourceColumn"] = true;
            var chartNote = "";
            if (format == "xlsx" && ChartBox.IsChecked == true)
            {
                var (chart, note) = await ChartRequest(doc, docs.IndexOf(doc));
                if (chart != null) args["chart"] = chart;
                chartNote = note;
            }
            if (_mask.Request() is { } mask) args["mask"] = mask;
            var result = await _engine.CallAsync("tableExport", args);
            // a change made meanwhile is not in the file
            for (int i = 0; i < docs.Count; i++)
                if (docs[i].Version == versions[i]) _uncopied.Remove(docs[i]);
            SetStatus($"已輸出：{path}");
            var notes = ExportNotes(format, docs);
            if (chartNote.Length > 0) notes += "\n" + chartNote;
            var masked = MaskNotes(result, format == "xlsx");
            if (masked.Length > 0) notes += "\n" + masked;
            new DoneDialog(path, notes, "輸出完成") { Owner = this }.ShowDialog();
        }
        catch (EngineException ex)
        {
            SetStatus("輸出失敗。");
            Tell(ex.Message, MessageBoxImage.Warning);
        }
        finally
        {
            _writing = false;
            UpdateState();
            FocusTable();
        }
    }

    private string ExportNotes(string format, List<SheetDoc> docs)
    {
        var lines = new List<string>
        {
            docs.Count > 1 ? $"已寫入 {docs.Count} 個表格，每個表格一個工作表。" : "已寫入 1 個表格。",
        };
        var doubts = docs.Sum(d => d.PendingCount);
        if (doubts > 0) lines.Add($"其中 {doubts} 格辨識有疑慮（檔案裡不另外標色），請對照原圖。");
        if (format == "csv")
        {
            if (_docs.Count > 1) lines.Add("CSV 只能放一個表格：這次存的是目前顯示的表格。");
            lines.Add("用 Excel 直接開啟 CSV 時，帳號、編號開頭的 0 可能會被拿掉；要完整保留請用「輸出 xlsx」。");
        }
        return string.Join("\n", lines);
    }

    /// <summary>The folder and the file name offered: date_source name next to the source;
    /// a picture from the clipboard is "date_截圖" in the documents folder.</summary>
    private static (string Folder, string Name) OutputName(string source)
    {
        var clip = source.Length == 0 || Path.GetFullPath(source).StartsWith(
            Path.GetFullPath(ClipboardImage.Folder) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
        var folder = clip ? "" : Path.GetDirectoryName(Path.GetFullPath(source)) ?? "";
        if (folder.Length == 0 || !Directory.Exists(folder))
            folder = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        var stem = clip ? "截圖" : Path.GetFileNameWithoutExtension(source);
        return (folder, $"{DateTime.Now:yyyyMMdd}_{stem}");
    }

    private static bool SamePath(string a, string b) =>
        string.Equals(Path.GetFullPath(a), Path.GetFullPath(b), StringComparison.OrdinalIgnoreCase);
}
