using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Win32;
using SheetTailor.Models;
using Tailor.Shared;

namespace SheetTailor;

/// <summary>批次處理 (功能 7): many files into one workbook.</summary>
public partial class MainWindow
{
    private async Task RunBatch()
    {
        if (_scan != null) return;
        var folder = BatchPage.Folder;
        var files = BatchPage.Files.ToList();
        if (folder.Length == 0 && files.Count == 0) return;
        var near = folder.Length > 0 ? folder : Path.GetDirectoryName(Path.GetFullPath(files[0])) ?? "";
        var dialog = new SaveFileDialog
        {
            Title = "批次處理結果要存到哪裡",
            Filter = "Excel 活頁簿|*.xlsx",
            DefaultExt = ".xlsx",
            AddExtension = true,
            FileName = $"{DateTime.Now:yyyyMMdd}_批次.xlsx",
            InitialDirectory = Directory.Exists(near) ? near : Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
        };
        if (dialog.ShowDialog(this) != true) return;
        var path = dialog.FileName;
        if (Locked(path))
        {
            // found out now, not after every file has been read
            Tell("這個檔案正被其他程式（例如 Excel）開啟，請關閉後再試，或換一個檔名。", MessageBoxImage.Warning);
            return;
        }

        var args = new JsonObject { ["out"] = path, ["mode"] = BatchPage.Mode, ["rocDate"] = BatchPage.Roc };
        if (folder.Length > 0) args["folder"] = folder;
        else args["paths"] = new JsonArray(files.Select(f => (JsonNode?)JsonValue.Create(f)).ToArray());
        if (_mask.Request() is { } mask) args["mask"] = mask;
        JsonNode? result = null;
        SetStatus("批次處理中…");
        var finished = await RunJob("批次處理中…", async cancel =>
        {
            _jobProgress = (stage, fraction) => (stage == "done" ? "完成" : stage, fraction);
            result = await _engine.CallAsync("tableBatch", args, cancel);
        });
        if (!finished || result?["summary"] is not JsonArray summary)
        {
            if (StatusText.Text == "已取消。") SetStatus("已取消批次處理，沒有產生檔案。");
            return;
        }
        BatchPage.ShowResults(summary);
        int Count(string name) => CellView.Number(result?[name]);
        int tables = Count("tables"), doubts = Count("doubts"), errors = Count("errors"), pending = Count("pending");
        var lines = new List<string> { $"處理 {Count("files")} 個檔案，寫入 {tables} 個表格。" };
        if (errors > 0) lines.Add($"{errors} 個檔案／頁處理失敗，原因列在「處理結果」工作表。");
        if (pending > 0) lines.Add($"{pending} 個表格欄位和總表對不上，放在「待處理」工作表。");
        if (doubts > 0) lines.Add($"共 {doubts} 格辨識有疑慮（檔案裡不另外標色），請對照原圖。");
        var masked = MaskNotes(result, xlsx: true);
        if (masked.Length > 0) lines.Add(masked + "（寫進檔案的檔名也一併檢查；畫面上的清單保留原檔名。）");
        SetStatus($"已輸出：{path}");
        new DoneDialog(path, string.Join("\n", lines), "批次處理完成") { Owner = this }.ShowDialog();
    }

    /// <summary>Whether another program holds the file.</summary>
    private static bool Locked(string path)
    {
        if (!File.Exists(path)) return false;
        try
        {
            using var file = File.Open(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
            return false;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return true;
        }
    }
}
