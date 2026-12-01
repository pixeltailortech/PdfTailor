using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Input;
using System.Windows.Threading;
using Microsoft.Win32;
using SheetTailor.Models;
using SheetTailor.Services;

namespace SheetTailor;

/// <summary>Getting a picture or a PDF page, and reading the tables in it.</summary>
public partial class MainWindow
{
    private static readonly string[] PictureTypes =
        { ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif" };
    private const string PictureFilter = "*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.webp;*.gif";

    /// <summary>What the conversion page shows: nothing yet, a PDF to choose from, or a table.</summary>
    private enum View { Empty, Pick, Work }

    private View _view = View.Empty;
    private CancellationTokenSource? _scan; // not null while a picture is being read
    private bool _opening;                  // while a PDF is being opened

    private void Switch(View view)
    {
        _view = view;
        EmptyState.Visibility = Shown(view == View.Empty);
        PdfPick.Visibility = Shown(view == View.Pick);
        Work.Visibility = Shown(view == View.Work);
        UpdateState();
    }

    private async void OnPaste(object sender, RoutedEventArgs e) => await PasteAsync();

    private async void OnOpen(object sender, RoutedEventArgs e) => await OpenDialog();

    private void OnBackToPdf(object sender, RoutedEventArgs e)
    {
        CommitTyping();
        Switch(View.Pick);
        PdfPick.FocusPages();
    }

    private void OnBackToTable(object sender, RoutedEventArgs e)
    {
        Switch(View.Work);
        FocusTable();
    }

    private async Task PasteAsync()
    {
        if (_scan != null || _opening) return;
        IDataObject? data = null;
        for (int attempt = 0; attempt < 5 && data == null; attempt++)
        {
            try { data = Clipboard.GetDataObject(); }
            catch (ExternalException) { await Task.Delay(80); } // another program is holding it
        }
        if (data == null)
        {
            SetStatus("剪貼簿正被其他程式使用，請再按一次 Ctrl+V。");
            return;
        }
        var (path, note) = Take(data);
        await Open(path, note, "剪貼簿裡沒有圖片。先按 Win+Shift+S 截圖，再按 Ctrl+V。");
    }

    private async Task OpenDialog()
    {
        if (_scan != null || _opening) return;
        var dialog = new OpenFileDialog
        {
            Title = "開啟圖片或 PDF",
            Filter = $"圖片或 PDF|{PictureFilter};*.pdf|圖片|{PictureFilter}|PDF|*.pdf|所有檔案|*.*",
        };
        if (dialog.ShowDialog(this) == true) await OpenFile(dialog.FileName, "");
    }

    private void OnDragOver(object sender, DragEventArgs e)
    {
        var ok = _scan == null && !_opening
            && (e.Data.GetDataPresent(DataFormats.FileDrop) || ClipboardImage.Has(e.Data));
        e.Effects = ok ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
    }

    private async void OnDrop(object sender, DragEventArgs e)
    {
        e.Handled = true;
        if (_scan != null || _opening) return;
        if (!ConvertPage.IsVisible)
        {
            await DropOnPage(e.Data);
            return;
        }
        var (path, note) = Take(e.Data); // the data is only good while the drop is being handled
        await Dispatcher.Yield(DispatcherPriority.Background); // let the other program finish the drag
        Activate();
        await Open(path, note, "拖進來的內容不是圖片或 PDF。");
    }

    /// <summary>A drop on the merge page adds pieces; on the batch page it chooses what to process.</summary>
    private async Task DropOnPage(IDataObject data)
    {
        string[]? files = null;
        string? picture = null;
        try
        {
            // the data is only good while the drop is being handled
            files = data.GetData(DataFormats.FileDrop) as string[];
            if (files is not { Length: > 0 } && MergePage.IsVisible) picture = ClipboardImage.Save(data);
        }
        catch (ExternalException) { return; }
        var merging = MergePage.IsVisible;
        await Dispatcher.Yield(DispatcherPriority.Background); // let the other program finish the drag
        Activate();
        if (!merging) BatchPage.Take(files ?? Array.Empty<string>());
        else if (files is { Length: > 0 }) await AddToMerge(files);
        else if (picture != null) await ReadPieces(new List<(JsonObject, string)> { (PictureSource(picture), "") });
        else SetStatus("拖進來的內容不是圖片或 PDF。");
    }

    /// <summary>The file in the data, or its picture saved as a file.</summary>
    private static (string? Path, string Note) Take(IDataObject data)
    {
        try
        {
            if (data.GetData(DataFormats.FileDrop) is string[] { Length: > 0 } files)
                return (files[0], files.Length > 1 ? "（一次處理一個檔案，這次只開第一個）" : "");
        }
        catch (ExternalException) { return (null, ""); }
        return (ClipboardImage.Save(data), "");
    }

    private async Task Open(string? path, string note, string nothing)
    {
        if (path == null) SetStatus(nothing);
        else await OpenFile(path, note);
    }

    private async Task OpenFile(string path, string note)
    {
        var type = Path.GetExtension(path).ToLowerInvariant();
        if (type == ".pdf")
            await OpenPdf(path, note);
        else if (!PictureTypes.Contains(type))
            Tell("只能開啟圖片（png、jpg、jpeg、bmp、tif、tiff、webp、gif）或 PDF。", MessageBoxImage.Information);
        else
            await Scan(new JsonObject { ["kind"] = "image", ["path"] = path }, note, "圖片裡沒有找到表格。");
    }

    /// <summary>Shows the pages of a PDF, to choose what to read.</summary>
    private async Task OpenPdf(string path, string note)
    {
        if (_scan != null || _opening) return;
        CommitTyping();
        ShowPage(NavConvert);
        _opening = true;
        UpdateState();
        try
        {
            SetStatus("正在讀取 PDF…");
            await PdfPick.Open(path);
            Switch(View.Pick);
            PdfPick.FocusPages();
            SetStatus($"在頁面上框出要辨識的表格，再按「辨識框選範圍」；也可以直接辨識整頁。{note}");
        }
        catch (EngineException ex)
        {
            SetStatus("無法開啟 PDF。");
            Tell(ex.Message, MessageBoxImage.Warning);
        }
        finally
        {
            _opening = false;
            UpdateState();
        }
    }

    private async Task ScanPage(string path, int page, Rect? region)
    {
        if (_opening) return;
        var source = new JsonObject { ["kind"] = "pdf", ["path"] = path, ["page"] = page };
        if (region is { } r) source["rect"] = new JsonArray(r.X, r.Y, r.Width, r.Height);
        await Scan(source, "", region == null
            ? $"第 {page} 頁沒有找到表格。可以框出表格範圍（包含表格外框）再試一次。"
            : "框選範圍裡沒有找到表格。可以框大一點（包含表格外框）再試一次。");
    }

    // ================================================================ reading the table
    private async Task Scan(JsonObject source, string note, string nothing)
    {
        if (_scan != null) return;
        CommitTyping();
        if (_uncopied.Count > 0 && !Ask("目前表格的修改還沒複製或輸出，要放棄並開始新的辨識嗎？")) return;

        var cancel = new CancellationTokenSource();
        _scan = cancel;
        ShowPage(NavConvert);
        ShowProgress("", 0);
        Busy.Visibility = Visibility.Visible;
        ConvertPage.IsEnabled = false;
        PdfPick.Paused = true;
        UpdateState();
        try
        {
            var args = new JsonObject { ["source"] = source, ["rocDate"] = Roc };
            var result = await _engine.CallAsync("tableScan", args, cancel.Token);
            var docs = (result?["tables"] as JsonArray)?.OfType<JsonObject>()
                .Select(table => new SheetDoc(table))
                .Where(doc => doc.Rows > 0 && doc.Cols > 0)
                .ToList() ?? new List<SheetDoc>();
            Busy.Visibility = Visibility.Collapsed;
            if (docs.Count == 0)
            {
                SetStatus(nothing);
                Tell(nothing, MessageBoxImage.Information);
                return;
            }
            _docs = docs;
            _uncopied.Clear();
            ConvertPage.IsEnabled = true;
            Choose(docs.OrderByDescending(doc => doc.Area).First());
            var seconds = CellView.Real(result?["elapsed"]);
            var doubts = docs.Sum(doc => doc.PendingCount);
            var hint = doubts > 0 ? $"黃色的 {doubts} 格辨識有疑慮，按 F8 逐一查看。" : "";
            SetStatus($"找到 {docs.Count} 個表格（{seconds:0.0} 秒）。{hint}{note}");
        }
        catch (EngineException ex) when (ex.Code == "cancelled")
        {
            SetStatus("已取消辨識。");
        }
        catch (EngineException ex)
        {
            Busy.Visibility = Visibility.Collapsed;
            SetStatus("辨識失敗。");
            Tell(ex.Message, MessageBoxImage.Warning);
        }
        finally
        {
            _scan = null;
            cancel.Dispose();
            Busy.Visibility = Visibility.Collapsed;
            ConvertPage.IsEnabled = true;
            PdfPick.Paused = false;
            UpdateState();
            if (_view == View.Pick) PdfPick.FocusPages();
            else FocusTable();
        }
    }

    private void OnCancel(object sender, RoutedEventArgs e) => _scan?.Cancel();

    private void ShowProgress(string stage, double fraction)
    {
        if (_scan != null && _jobProgress != null) // merging or batch: the job words its own progress
        {
            var (text, part) = _jobProgress(stage, fraction);
            BusyBar.Value = Math.Clamp(part, 0, 1);
            BusyText.Text = text;
            return;
        }
        // pictures of PDF pages report their own progress; they are not what is being waited for
        if (_scan == null || stage == "done" || stage.StartsWith("頁", StringComparison.Ordinal)) return;
        BusyBar.Value = Math.Clamp(fraction, 0, 1);
        BusyText.Text = stage switch
        {
            "load" => "讀取圖片…",
            "render" => "讀取 PDF 頁面…",
            "detect" => "尋找表格…",
            "grid" => "分析格線…",
            "ocr" => "辨識文字…",
            _ => "辨識中…",
        };
    }

    /// <summary>Keys of the PDF page on screen.</summary>
    private bool PickKey(Key key)
    {
        switch (key)
        {
            case Key.Enter: PdfPick.Start(); return true;
            case Key.Escape: PdfPick.ClearRegion(); return true;
            case Key.PageUp: PdfPick.Turn(-1); return true;
            case Key.PageDown: PdfPick.Turn(1); return true;
            default: return false;
        }
    }
}
