using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Win32;
using SheetTailor.Models;
using SheetTailor.Services;
using SheetTailor.Views;

namespace SheetTailor;

/// <summary>接續合併 (功能 6): reading the pieces, and putting them together into one table.</summary>
public partial class MainWindow
{
    private bool _merging; // while the engine puts the pieces together
    // set while a merge or batch job runs: what the cover says for a progress report
    private Func<string, double, (string Text, double Fraction)>? _jobProgress;

    /// <summary>
    /// Runs a long engine job under the busy cover; Esc cancels it. True when it ran to the end.
    /// </summary>
    private async Task<bool> RunJob(string first, Func<CancellationToken, Task> job)
    {
        if (_scan != null) return false;
        var cancel = new CancellationTokenSource();
        _scan = cancel;
        BusyBar.Value = 0;
        BusyText.Text = first;
        Busy.Visibility = Visibility.Visible;
        ConvertPage.IsEnabled = MergePage.IsEnabled = BatchPage.IsEnabled = false;
        PdfPick.Paused = true;
        UpdateState();
        try
        {
            await job(cancel.Token);
            return true;
        }
        catch (EngineException ex) when (ex.Code == "cancelled")
        {
            SetStatus("已取消。");
        }
        catch (OperationCanceledException)
        {
            SetStatus("已取消。");
        }
        catch (EngineException ex)
        {
            Busy.Visibility = Visibility.Collapsed;
            SetStatus("處理失敗。");
            Tell(ex.Message, MessageBoxImage.Warning);
        }
        finally
        {
            _scan = null;
            _jobProgress = null;
            cancel.Dispose();
            Busy.Visibility = Visibility.Collapsed;
            ConvertPage.IsEnabled = MergePage.IsEnabled = BatchPage.IsEnabled = true;
            PdfPick.Paused = false;
            UpdateState();
        }
        return false;
    }

    // ================================================================ adding pieces
    private async Task PasteToMerge()
    {
        if (_scan != null || _merging) return;
        IDataObject? data = null;
        for (int attempt = 0; attempt < 5 && data == null; attempt++)
        {
            try { data = Clipboard.GetDataObject(); }
            catch (ExternalException) { await Task.Delay(80); } // another program is holding it
        }
        if (data == null) SetStatus("剪貼簿正被其他程式使用，請再按一次 Ctrl+V。");
        else await TakeForMerge(data, "剪貼簿裡沒有圖片。先按 Win+Shift+S 截圖，再按 Ctrl+V。");
    }

    /// <summary>Files, or a picture, pasted or dropped on the merge page.</summary>
    private async Task TakeForMerge(IDataObject data, string nothing)
    {
        string[]? files = null;
        string? picture = null;
        try
        {
            files = data.GetData(DataFormats.FileDrop) as string[];
            if (files is not { Length: > 0 }) picture = ClipboardImage.Save(data);
        }
        catch (ExternalException) { }
        if (files is { Length: > 0 }) await AddToMerge(files);
        else if (picture != null) await ReadPieces(new List<(JsonObject, string)> { (PictureSource(picture), "") });
        else SetStatus(nothing);
    }

    private static JsonObject PictureSource(string picture) => new() { ["kind"] = "image", ["path"] = picture };

    private async Task AddDialog()
    {
        if (_scan != null || _merging) return;
        var dialog = new OpenFileDialog
        {
            Title = "加入要合併的圖片或 PDF", Multiselect = true,
            Filter = $"圖片或 PDF|{PictureFilter};*.pdf|所有檔案|*.*",
        };
        if (dialog.ShowDialog(this) == true) await AddToMerge(dialog.FileNames);
    }

    /// <summary>Reads files into pieces, in name order; of a PDF the user picks the pages first.</summary>
    private async Task AddToMerge(string[] files)
    {
        if (_scan != null || _merging) return;
        var work = new List<(JsonObject Source, string Label)>();
        var skipped = new List<string>();
        foreach (var path in NaturalOrder.ByName(files))
        {
            var name = Path.GetFileName(path);
            var type = Path.GetExtension(path).ToLowerInvariant();
            if (PictureTypes.Contains(type))
                work.Add((PictureSource(path), name));
            else if (type == ".pdf")
            {
                try
                {
                    var info = await _engine.CallAsync("tablePdfInfo", new JsonObject { ["path"] = path });
                    var count = CellView.Number(info?["pageCount"]);
                    IReadOnlyList<int> pages = new[] { 1 };
                    if (count > 1)
                    {
                        var ask = new PageRangeDialog(path, count) { Owner = this };
                        if (ask.ShowDialog() != true) continue;
                        pages = ask.Pages;
                    }
                    foreach (var page in pages)
                        work.Add((new JsonObject { ["kind"] = "pdf", ["path"] = path, ["page"] = page }, $"{name} p{page}"));
                }
                catch (EngineException ex)
                {
                    skipped.Add($"{name}：{ex.Message}");
                }
            }
            else skipped.Add($"{name}：不是圖片或 PDF");
        }
        await ReadPieces(work, skipped);
    }

    private async Task ReadPieces(List<(JsonObject Source, string Label)> work, List<string>? skipped = null)
    {
        skipped ??= new List<string>();
        var added = 0;
        if (work.Count > 0)
        {
            await RunJob("辨識中…", async cancel =>
            {
                for (int i = 0; i < work.Count; i++)
                {
                    cancel.ThrowIfCancellationRequested();
                    var (source, label) = work[i];
                    var name = label.Length > 0 ? label : "截圖";
                    var title = work.Count > 1 ? $"辨識 {name}（{i + 1}/{work.Count}）" : $"辨識 {name}";
                    var done = i;
                    _jobProgress = (_, fraction) => (title, (done + fraction) / work.Count);
                    BusyText.Text = title;
                    try
                    {
                        var args = new JsonObject { ["source"] = source, ["rocDate"] = Roc };
                        var result = await _engine.CallAsync("tableScan", args, cancel);
                        var docs = (result?["tables"] as JsonArray)?.OfType<JsonObject>()
                            .Select(table => new SheetDoc(table))
                            .Where(doc => doc.Rows > 0 && doc.Cols > 0)
                            .ToList() ?? new List<SheetDoc>();
                        if (docs.Count == 0)
                        {
                            skipped.Add($"{name}：沒有找到表格");
                            continue;
                        }
                        // the frames of a multi-page TIFF are pieces of their own
                        var picture = CellView.Str(source["kind"]) == "image"; // a PDF label has its page already
                        foreach (var frame in docs.GroupBy(d => CellView.Number(d.Json["source"]?["page"], 1)))
                        {
                            var extra = picture && frame.Key > 1 ? $" p{frame.Key}" : "";
                            MergePage.Add(new MergePiece(frame.ToList(), label.Length > 0 ? label + extra : ""));
                            added++;
                        }
                    }
                    catch (EngineException ex) when (ex.Code == "user")
                    {
                        skipped.Add($"{name}：{ex.Message}");
                    }
                }
            });
        }
        if (added > 0) SetStatus($"已加入 {added} 段，目前共 {MergePage.Pieces.Count} 段。");
        if (skipped.Count > 0)
        {
            SetStatus($"已加入 {added} 段，{skipped.Count} 個沒有加入。");
            Tell("以下沒有加入：\n" + string.Join("\n", skipped.Take(12))
                 + (skipped.Count > 12 ? $"\n…共 {skipped.Count} 個" : ""), MessageBoxImage.Information);
        }
    }

    // ================================================================ merging
    private async Task MergePieces()
    {
        var pieces = MergePage.Pieces.ToList();
        if (_scan != null || _merging || pieces.Count < 2) return;
        var tables = new JsonArray();
        for (int i = 0; i < pieces.Count; i++)
        {
            var table = (JsonObject)pieces[i].Table.Json.DeepClone();
            if (table["source"] is not JsonObject source) table["source"] = source = new JsonObject();
            source["label"] = pieces[i].Label(i + 1);
            tables.Add((JsonNode)table);
        }
        var maps = new JsonNode?[pieces.Count];

        _merging = true;
        UpdateState();
        try
        {
            while (true)
            {
                SetStatus("正在合併…");
                var args = new JsonObject
                {
                    ["tables"] = tables.DeepClone(),
                    ["dropRepeatedHeader"] = MergePage.DropHeader,
                    ["keepPageSubtotal"] = MergePage.KeepSubtotal,
                    ["maps"] = new JsonArray(maps.Select(m => m?.DeepClone()).ToArray()),
                    ["rocDate"] = Roc,
                };
                var result = await _engine.CallAsync("tableMerge", args);
                // columns that do not line up: one question at a time, then merge again
                if ((result?["conflicts"] as JsonArray)?.OfType<JsonObject>().FirstOrDefault() is { } conflict)
                {
                    var dialog = new ColumnMapDialog(conflict) { Owner = this };
                    var index = CellView.Number(conflict["index"], -1);
                    if (dialog.ShowDialog() != true || index < 0 || index >= maps.Length || maps[index] != null)
                    {
                        SetStatus("已取消合併。");
                        return;
                    }
                    maps[index] = dialog.Map();
                    continue;
                }
                if (result?["table"] is not JsonObject merged) return;
                CommitTyping();
                if (_uncopied.Count > 0 && !Ask("「表格轉換」頁的表格修改還沒複製或輸出，要放棄並改成合併結果嗎？"))
                {
                    SetStatus("已取消合併。");
                    return;
                }
                var doc = new SheetDoc(merged);
                _docs = new List<SheetDoc> { doc };
                _uncopied.Clear();
                ShowPage(NavConvert);
                Choose(doc);
                SetStatus($"已合併 {pieces.Count} 段，共 {doc.Rows} 列。可以在這裡檢查、修改和輸出。");
                var notes = (result["notes"] as JsonArray)?.Select(CellView.Str).ToList() ?? new List<string>();
                if (notes.Count > 0)
                    Tell("合併完成。請留意：\n" + string.Join("\n", notes.Take(15)), MessageBoxImage.Information);
                return;
            }
        }
        catch (EngineException ex)
        {
            SetStatus("合併失敗。");
            Tell(ex.Message, MessageBoxImage.Warning);
        }
        finally
        {
            _merging = false;
            UpdateState();
        }
    }
}
