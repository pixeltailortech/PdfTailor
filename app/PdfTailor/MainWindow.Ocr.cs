using System.Collections.ObjectModel;
using System.ComponentModel;
using System.IO;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Win32;
using PdfTailor.Engine;

namespace PdfTailor;

// "圖片轉文字" page: OCR of picture files, pasted images, screenshots and folders of images.
// The engine's ocrImage command does the reading; this page queues pictures, shows each
// result beside its picture, and copies or saves the text.
public partial class MainWindow
{
    private static readonly string[] ImageExts = { ".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".tif", ".tiff", ".webp", ".gif" };
    private const string ImageFilter = "圖片 (*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.webp;*.gif)|*.png;*.jpg;*.jpeg;*.jfif;*.bmp;*.tif;*.tiff;*.webp;*.gif|所有檔案 (*.*)|*.*";

    private readonly ObservableCollection<OcrItem> _ocrItems = new();
    private OcrItem? _ocrSel;
    private bool _ocrRunning;
    private static readonly string ClipDir = Path.Combine(Path.GetTempPath(), "PdfTailor", "clips", Environment.ProcessId.ToString());

    private void InitOcr()
    {
        OcrList.ItemsSource = _ocrItems;
        _ocrItems.CollectionChanged += (_, _) => UpdateOcrView();
        UpdateOcrView();
    }

    private void OnNavOcr(object sender, RoutedEventArgs e) => SetMode(Mode.Ocr);

    private bool OcrMerged => OcrMergeBox.IsChecked == true;

    // ================================================================ adding pictures
    private void OnOcrAddFiles(object sender, RoutedEventArgs e) => PickOcrFiles();

    private void PickOcrFiles()
    {
        var dlg = new OpenFileDialog { Multiselect = true, Title = "選擇要辨識的圖片", Filter = ImageFilter };
        if (dlg.ShowDialog(this) == true) AddOcrPaths(dlg.FileNames);
    }

    private void OnOcrAddFolder(object sender, RoutedEventArgs e)
    {
        var dlg = new OpenFolderDialog { Title = "選擇圖片資料夾（只讀這一層，不含子資料夾）", Multiselect = true };
        if (dlg.ShowDialog(this) == true) AddOcrPaths(dlg.FolderNames);
    }

    private static bool IsImageFile(string path) =>
        ImageExts.Contains(Path.GetExtension(path), StringComparer.OrdinalIgnoreCase);

    /// <summary>Adds files and the top level of folders; anything else is counted and reported.</summary>
    private void AddOcrPaths(IEnumerable<string> paths)
    {
        int added = 0, skipped = 0, pdfs = 0, dupes = 0;
        var files = new List<string>();
        foreach (var p in paths)
        {
            if (Directory.Exists(p))
            {
                try
                {
                    var inDir = Directory.EnumerateFiles(p).Where(IsImageFile).ToList();
                    inDir.Sort(NaturalCompare);   // Explorer order: 2.png before 10.png
                    files.AddRange(inDir);
                    if (inDir.Count == 0) skipped++;
                }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { skipped++; }
            }
            else if (File.Exists(p) && IsImageFile(p)) files.Add(p);
            else if (p.EndsWith(".pdf", StringComparison.OrdinalIgnoreCase)) pdfs++;
            else skipped++;
        }
        foreach (var f in files)
        {
            if (_ocrItems.Any(i => !i.IsClip && string.Equals(i.FullPath, f, StringComparison.OrdinalIgnoreCase))) { dupes++; continue; }
            _ocrItems.Add(new OcrItem(f, Path.GetFileName(f), isClip: false));
            added++;
        }
        var msg = new List<string>();
        if (added > 0) msg.Add($"加入 {added} 張圖片");
        if (dupes > 0) msg.Add($"{dupes} 張已在清單中");
        if (skipped > 0) msg.Add($"略過 {skipped} 個非圖片項目");
        if (pdfs > 0) msg.Add("PDF 請改用「編輯 PDF」或「PDF 轉 Word」");
        if (msg.Count > 0) SetStatus(string.Join("，", msg) + "。");
        if (added > 0)
        {
            OcrList.SelectedItem = _ocrItems[^added];
            OcrList.ScrollIntoView(_ocrItems[^1]);
            if (added == 1 && OcrAutoOpenBox.IsChecked == true) OpenOcrViewer(_ocrItems[^1]);
            _ = ProcessOcrQueueAsync();
        }
    }

    [DllImport("shlwapi.dll", CharSet = CharSet.Unicode)]
    private static extern int StrCmpLogicalW(string a, string b);

    private static int NaturalCompare(string a, string b)
    {
        try { return StrCmpLogicalW(Path.GetFileName(a), Path.GetFileName(b)); }
        catch { return string.Compare(a, b, StringComparison.OrdinalIgnoreCase); }
    }

    // ---- clipboard / drag-and-drop data --------------------------------------------------
    /// <summary>Files copied in Explorer, or an image (a screenshot, a picture copied from a browser or Office).</summary>
    private bool PasteIntoOcr(string label = "貼上的圖片")
    {
        IDataObject? data = null;
        for (int i = 0; i < 5 && data == null; i++)   // the clipboard can be briefly locked by the app that just wrote it
        {
            try { data = Clipboard.GetDataObject(); }
            catch (COMException) { Thread.Sleep(60); }
        }
        if (data == null) { SetStatus("剪貼簿目前無法讀取，請再試一次。"); return false; }
        if (data.GetDataPresent(DataFormats.FileDrop) && data.GetData(DataFormats.FileDrop) is string[] files && files.Length > 0)
        {
            AddOcrPaths(files);
            return true;
        }
        var png = SaveImageData(data);
        if (png == null) { SetStatus("剪貼簿裡沒有圖片。先用 Win+Shift+S 截圖或複製一張圖片，再按 Ctrl+V。"); return false; }
        AddClip(png, label);
        return true;
    }

    private void AddClip(string png, string label)
    {
        var item = new OcrItem(png, $"{label} {DateTime.Now:HH:mm:ss}", isClip: true);
        _ocrItems.Add(item);
        OcrList.SelectedItem = item;
        OcrList.ScrollIntoView(item);
        SetStatus($"已加入{label}。");
        if (OcrAutoOpenBox.IsChecked == true || _ocrViewer != null) OpenOcrViewer(item);
        _ = ProcessOcrQueueAsync();
    }

    /// <summary>Writes the image in a data object to a temporary PNG. PNG data is taken as is;
    /// a DIB is turned into a BMP and re-encoded, which drops the alpha channel that some
    /// programs leave at zero (WPF's own Clipboard.GetImage then shows a blank picture).</summary>
    private static string? SaveImageData(IDataObject data)
    {
        try
        {
            Directory.CreateDirectory(ClipDir);
            var path = Path.Combine(ClipDir, $"clip-{DateTime.Now:yyyyMMdd-HHmmss-fff}.png");
            if (data.GetDataPresent("PNG") && data.GetData("PNG") is MemoryStream pngStream)
            {
                File.WriteAllBytes(path, pngStream.ToArray());
                return path;
            }
            BitmapSource? bmp = null;
            if (data.GetDataPresent(DataFormats.Dib) && data.GetData(DataFormats.Dib) is MemoryStream dib)
                bmp = DecodeDib(dib.ToArray());
            if (bmp == null && data.GetDataPresent(DataFormats.Bitmap))
                bmp = data.GetData(DataFormats.Bitmap) as BitmapSource;
            if (bmp == null) return null;
            var enc = new PngBitmapEncoder();
            enc.Frames.Add(BitmapFrame.Create(bmp));
            using (var fs = File.Create(path)) enc.Save(fs);
            return path;
        }
        catch (Exception ex) when (ex is IOException or NotSupportedException or ExternalException or ArgumentException or InvalidOperationException)
        {
            return null;
        }
    }

    /// <summary>A packed DIB (BITMAPINFO + pixels) with a BMP file header in front, decoded.</summary>
    private static BitmapSource? DecodeDib(byte[] dib)
    {
        if (dib.Length < 40) return null;
        int headerSize = BitConverter.ToInt32(dib, 0);
        short bpp = BitConverter.ToInt16(dib, 14);
        int compression = BitConverter.ToInt32(dib, 16);
        int clrUsed = BitConverter.ToInt32(dib, 32);
        int masks = headerSize == 40 && (compression == 3 || compression == 6) ? (compression == 3 ? 12 : 16) : 0;
        int palette = clrUsed > 0 ? clrUsed : bpp <= 8 ? 1 << bpp : 0;
        int offset = 14 + headerSize + masks + palette * 4;
        var file = new byte[14 + dib.Length];
        file[0] = (byte)'B'; file[1] = (byte)'M';
        BitConverter.GetBytes(file.Length).CopyTo(file, 2);
        BitConverter.GetBytes(offset).CopyTo(file, 10);
        Buffer.BlockCopy(dib, 0, file, 14, dib.Length);
        using var ms = new MemoryStream(file);
        var dec = new BmpBitmapDecoder(ms, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
        BitmapSource frame = dec.Frames[0];
        if (frame.Format == PixelFormats.Bgra32 || frame.Format == PixelFormats.Pbgra32)
            frame = new FormatConvertedBitmap(frame, PixelFormats.Bgr32, null, 0);   // ignore the alpha byte
        if (!frame.IsFrozen && frame.CanFreeze) frame.Freeze();
        return frame;
    }

    /// <summary>Drop on the window while the image-to-text page is showing.</summary>
    private void DropIntoOcr(DragEventArgs e)
    {
        if (e.Data.GetDataPresent(DataFormats.FileDrop) && e.Data.GetData(DataFormats.FileDrop) is string[] files)
        {
            AddOcrPaths(files);
            return;
        }
        var png = SaveImageData(e.Data);   // a picture dragged out of a browser
        if (png != null) AddClip(png, "拖放的圖片");
    }

    // ================================================================ recognising
    private async Task ProcessOcrQueueAsync()
    {
        if (_ocrRunning) return;   // the running loop picks up pictures added meanwhile
        if (_busy) { SetStatus("等目前的工作完成後再開始辨識。"); return; }
        _ocrRunning = true;
        bool cancelled = false;
        try
        {
            await Run("辨識圖片中…", async ct =>
            {
                OcrItem? item;
                while ((item = _ocrItems.FirstOrDefault(i => i.State == OcrState.Pending)) != null)
                {
                    ct.ThrowIfCancellationRequested();
                    int done = _ocrItems.Count(i => i.State is OcrState.Done or OcrState.Failed);
                    int total = done + _ocrItems.Count(i => i.State == OcrState.Pending);
                    Progress.IsIndeterminate = false;
                    Progress.Value = total == 0 ? 0 : (double)done / total;
                    SetStatus($"辨識第 {done + 1} / {total} 張：{item.Name}…（Esc 取消）");
                    item.State = OcrState.Running;
                    try
                    {
                        var r = (await _engine.CallAsync("ocrImage", new JsonObject { ["path"] = item.FullPath, ["quality"] = OcrQuality }, ct))!.AsObject();
                        item.SetResult(r);
                    }
                    catch (EngineException ex) when (ex.Code == "cancelled")
                    {
                        item.State = OcrState.Pending;
                        cancelled = true;
                        throw;
                    }
                    catch (EngineException ex)
                    {
                        item.Fail(ex.Message);
                    }
                    UpdateOcrView();
                }
            }, showBeam: false);
        }
        catch (OperationCanceledException) { cancelled = true; SetStatus("已取消。"); }
        finally
        {
            _ocrRunning = false;
            foreach (var i in _ocrItems.Where(i => i.State == OcrState.Running || cancelled && i.State == OcrState.Pending)) i.State = OcrState.Cancelled;
            UpdateOcrView();
        }
        if (!cancelled && _ocrItems.Any(i => i.State == OcrState.Pending))
        {
            // added in the moment between the last picture and the end of the run
            _ = ProcessOcrQueueAsync();
            return;
        }
        int ok = _ocrItems.Count(i => i.State == OcrState.Done), bad = _ocrItems.Count(i => i.State == OcrState.Failed);
        int stopped = _ocrItems.Count(i => i.State == OcrState.Cancelled);
        if (stopped == 0 && ok + bad > 0)
            SetStatus($"辨識完成：{ok} 張" + (bad > 0 ? $"，{bad} 張失敗" : "") + "。雙擊圖片開啟檢視視窗，點文字框即可複製。");
    }

    private void OnOcrRetry(object sender, RoutedEventArgs e)
    {
        var sel = OcrList.SelectedItems.Cast<OcrItem>().ToList();
        if (sel.Count == 0) sel = _ocrItems.Where(i => i.State is OcrState.Failed or OcrState.Cancelled).ToList();
        if (sel.Count == 0) { SetStatus("先選取要重新辨識的圖片。"); return; }
        if (sel.Any(i => i.UserText != null))
        {
            var r = MessageBox.Show(this, "重新辨識會清除你在結果中做的修改，要繼續嗎？", "PdfTailor", MessageBoxButton.YesNo, MessageBoxImage.Question);
            if (r != MessageBoxResult.Yes) return;
        }
        foreach (var i in sel.Where(i => i.State != OcrState.Running)) i.Reset();
        _ = ProcessOcrQueueAsync();
    }

    private void OnOcrRemove(object sender, RoutedEventArgs e) => RemoveSelectedOcr();

    private void RemoveSelectedOcr()
    {
        var sel = OcrList.SelectedItems.Cast<OcrItem>().Where(i => i.State != OcrState.Running).ToList();
        foreach (var i in sel) _ocrItems.Remove(i);
    }

    private void OnOcrClear(object sender, RoutedEventArgs e)
    {
        if (_ocrItems.Count == 0) return;
        if (_ocrItems.Any(i => i.UserText != null))
        {
            var r = MessageBox.Show(this, "清單中有修改過的辨識結果，確定要清空嗎？", "PdfTailor", MessageBoxButton.YesNo, MessageBoxImage.Question);
            if (r != MessageBoxResult.Yes) return;
        }
        if (_ocrRunning) _cts?.Cancel();
        foreach (var i in _ocrItems.Where(i => i.State != OcrState.Running).ToList()) _ocrItems.Remove(i);
    }

    // ================================================================ selection / viewer
    private OcrViewer? _ocrViewer;

    private List<OcrItem> SelectedOcr() =>
        OcrList.SelectedItems.Cast<OcrItem>().OrderBy(i => _ocrItems.IndexOf(i)).ToList();

    private void OnOcrSelectionChanged(object sender, System.Windows.Controls.SelectionChangedEventArgs e)
    {
        _ocrSel = OcrList.SelectedItem as OcrItem;
        UpdateOcrButtons();
    }

    private void OnOcrDoubleClick(object sender, MouseButtonEventArgs e)
    {
        if (e.OriginalSource is DependencyObject d && System.Windows.Controls.ItemsControl.ContainerFromElement(OcrList, d) is System.Windows.Controls.ListViewItem { Content: OcrItem item })
            OpenOcrViewer(item);
    }

    private void OnOcrOpen(object sender, RoutedEventArgs e)
    {
        if (_ocrSel != null) OpenOcrViewer(_ocrSel);
    }

    private void OpenOcrViewer(OcrItem item)
    {
        if (_ocrViewer == null)
        {
            _ocrViewer = new OcrViewer(this, _ocrItems, item, OcrMerged) { Owner = this };
            _ocrViewer.Show();
        }
        else
        {
            _ocrViewer.ShowItem(item);
            if (_ocrViewer.WindowState == WindowState.Minimized) _ocrViewer.WindowState = WindowState.Normal;
            _ocrViewer.Activate();
        }
    }

    internal void OcrViewerClosed(OcrViewer v)
    {
        if (ReferenceEquals(v, _ocrViewer)) _ocrViewer = null;
        Activate();
    }

    /// <summary>Ctrl+V in the viewer: the new picture joins the list and the viewer switches to it.</summary>
    internal void PasteFromViewer() => PasteIntoOcr();

    internal void SetOcrMerged(bool merged)
    {
        OcrMergeBox.IsChecked = merged;
    }

    private void OnOcrMergeToggled(object sender, RoutedEventArgs e)
    {
        _ocrViewer?.SetMerged(OcrMerged);
        SetStatus(OcrMerged ? "全文：合併段落（折行接成整段）。" : "全文：保留圖片上的每一行。");
    }

    private void UpdateOcrView()
    {
        if (OcrEmptyHint == null) return;
        OcrEmptyHint.Visibility = _ocrItems.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        if (_ocrSel != null && !_ocrItems.Contains(_ocrSel)) _ocrSel = null;
        int done = _ocrItems.Count(i => i.State == OcrState.Done), bad = _ocrItems.Count(i => i.State == OcrState.Failed);
        int waiting = _ocrItems.Count(i => i.State is OcrState.Pending or OcrState.Running);
        OcrSummary.Text = _ocrItems.Count == 0 ? "尚未加入圖片"
            : $"共 {_ocrItems.Count} 張：完成 {done}" + (waiting > 0 ? $"、等待 {waiting}" : "") + (bad > 0 ? $"、失敗 {bad}" : "");
        UpdateOcrButtons();
    }

    private void UpdateOcrButtons()
    {
        var sel = SelectedOcr();
        bool selDone = sel.Any(i => i.State == OcrState.Done);
        bool any = _ocrItems.Any(i => i.State == OcrState.Done);
        OcrOpenButton.IsEnabled = _ocrSel != null;
        OcrCopyButton.IsEnabled = selDone;
        OcrSaveButton.IsEnabled = selDone;
        OcrCopyAllButton.IsEnabled = any;
        OcrSaveAllButton.IsEnabled = any;
    }

    // ================================================================ copy / save
    private static string Combined(List<OcrItem> done, bool merged) => done.Count == 1
        ? done[0].Display(merged)
        : string.Join("\r\n\r\n", done.Select(i => $"──── {i.Name} ────\r\n{i.Display(merged)}"));

    private void OnOcrCopy(object sender, RoutedEventArgs e)
    {
        var done = SelectedOcr().Where(i => i.State == OcrState.Done).ToList();
        if (done.Count == 0) return;
        var text = Combined(done, OcrMerged);
        if (text.Length == 0) { SetStatus("所選圖片沒有辨識到文字。"); return; }
        SetStatus(ClipText.Set(text) ? (done.Count == 1 ? $"已複製「{done[0].Name}」的全文。" : $"已複製 {done.Count} 張圖片的全文。") : "剪貼簿正被其他程式使用，請再試一次。");
    }

    private void OnOcrCopyAll(object sender, RoutedEventArgs e)
    {
        var done = _ocrItems.Where(i => i.State == OcrState.Done).ToList();
        if (done.Count == 0) return;
        var text = Combined(done, OcrMerged);
        if (text.Length == 0) { SetStatus("沒有辨識到任何文字。"); return; }
        SetStatus(ClipText.Set(text) ? $"已複製 {done.Count} 張圖片的文字。" : "剪貼簿正被其他程式使用，請再試一次。");
    }

    private static readonly Encoding Utf8Bom = new UTF8Encoding(true);

    private void OnOcrSave(object sender, RoutedEventArgs e)
    {
        var done = SelectedOcr().Where(i => i.State == OcrState.Done).ToList();
        if (done.Count == 1) SaveOcrItemAs(done[0], this, OcrMerged);
        else if (done.Count > 1) SaveOcrTxts(done);
    }

    /// <summary>Save dialog for one picture's text (also used by the viewer).</summary>
    internal void SaveOcrItemAs(OcrItem item, Window owner, bool merged)
    {
        var dlg = new SaveFileDialog
        {
            Title = "存成文字檔",
            Filter = "文字檔 (*.txt)|*.txt",
            FileName = item.TxtName,
            InitialDirectory = item.IsClip ? Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments) : Path.GetDirectoryName(item.FullPath),
            AddExtension = true,
            DefaultExt = ".txt",
        };
        if (dlg.ShowDialog(owner) != true) return;
        try
        {
            File.WriteAllText(dlg.FileName, item.Display(merged), Utf8Bom);
            SetStatus($"已存檔：{dlg.FileName}");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            MessageBox.Show(owner, $"無法存檔：{ex.Message}", "PdfTailor", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private void OnOcrSaveAll(object sender, RoutedEventArgs e) =>
        SaveOcrTxts(_ocrItems.Where(i => i.State == OcrState.Done).ToList());

    /// <summary>One .txt per picture, beside the picture (same name). Pasted pictures have no
    /// folder of their own: the user picks one for them.</summary>
    private void SaveOcrTxts(List<OcrItem> done)
    {
        if (done.Count == 0) return;

        string? clipDir = null;
        if (done.Any(i => i.IsClip))
        {
            var dlg = new OpenFolderDialog { Title = "貼上的圖片沒有所在資料夾，選擇要把它們的 .txt 存到哪裡" };
            if (dlg.ShowDialog(this) != true) return;
            clipDir = dlg.FolderName;
        }

        var targets = done.Select(i => (Item: i, Path: Path.Combine(i.IsClip ? clipDir! : Path.GetDirectoryName(i.FullPath)!, i.TxtName))).ToList();
        // two pasted pictures, or a.png and a.jpg, would land on one name
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        for (int k = 0; k < targets.Count; k++)
        {
            var p = targets[k].Path;
            if (!seen.Add(p))
            {
                var dir = Path.GetDirectoryName(p)!;
                var stem = Path.GetFileNameWithoutExtension(p);
                int n = 2;
                while (!seen.Add(p = Path.Combine(dir, $"{stem} ({n}).txt"))) n++;
                targets[k] = (targets[k].Item, p);
            }
        }

        var existing = targets.Count(t => File.Exists(t.Path));
        bool overwrite = true;
        if (existing > 0)
        {
            var r = MessageBox.Show(this, $"有 {existing} 個 .txt 已經存在。\n\n是：覆寫\n否：略過已存在的檔案\n取消：不存檔",
                "PdfTailor", MessageBoxButton.YesNoCancel, MessageBoxImage.Question);
            if (r == MessageBoxResult.Cancel) return;
            overwrite = r == MessageBoxResult.Yes;
        }

        int saved = 0, skipped = 0;
        var errors = new List<string>();
        foreach (var (item, path) in targets)
        {
            if (!overwrite && File.Exists(path)) { skipped++; continue; }
            try
            {
                File.WriteAllText(path, item.Display(OcrMerged), Utf8Bom);
                saved++;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                errors.Add($"{item.Name}：{ex.Message}");
            }
        }
        SetStatus($"已存 {saved} 個 .txt" + (skipped > 0 ? $"，略過 {skipped} 個已存在的檔案" : "") + (errors.Count > 0 ? $"，{errors.Count} 個失敗" : "") + "。");
        if (errors.Count > 0)
            MessageBox.Show(this, "以下檔案無法存檔：\n\n" + string.Join("\n", errors.Take(10)), "PdfTailor", MessageBoxButton.OK, MessageBoxImage.Warning);
    }

    // ================================================================ keys / cleanup
    /// <summary>Keyboard on the image-to-text page. Returns true when the key was used.</summary>
    private bool OcrKey(KeyEventArgs e)
    {
        bool ctrl = (Keyboard.Modifiers & ModifierKeys.Control) != 0;
        bool typing = Keyboard.FocusedElement is System.Windows.Controls.TextBox;
        if (ctrl && e.Key == Key.V)
        {
            bool picture;
            try { picture = Clipboard.ContainsImage() || Clipboard.ContainsFileDropList() || Clipboard.ContainsData("PNG"); }
            catch (COMException) { picture = false; }
            if (typing && !picture) return false;
            PasteIntoOcr();
            return true;
        }
        if (ctrl && e.Key == Key.O) { PickOcrFiles(); return true; }
        if (ctrl && e.Key == Key.S) { OnOcrSave(this, e); return true; }
        if (e.Key == Key.Escape && _busy) { _cts?.Cancel(); return true; }
        if (typing) return false;
        if (e.Key == Key.Enter && _ocrSel != null) { OpenOcrViewer(_ocrSel); return true; }
        if (e.Key == Key.Delete) { RemoveSelectedOcr(); return true; }
        if (ctrl && e.Key == Key.A) { OcrList.SelectAll(); return true; }
        return false;
    }

    private static void CleanupOcrClips()
    {
        try { if (Directory.Exists(ClipDir)) Directory.Delete(ClipDir, true); }
        catch { /* temp files: best effort */ }
    }
}

public enum OcrState { Pending, Running, Done, Failed, Cancelled }

/// <summary>One picture on the image-to-text page and what was read from it.</summary>
public sealed class OcrItem : INotifyPropertyChanged
{
    public OcrItem(string path, string name, bool isClip)
    {
        FullPath = path;
        Name = name;
        IsClip = isClip;
    }

    public string FullPath { get; }
    public string Name { get; }
    public bool IsClip { get; }   // pasted or a screenshot: lives in a temp folder

    private OcrState _state = OcrState.Pending;
    public OcrState State
    {
        get => _state;
        set { _state = value; Changed(); Changed(nameof(StatusLabel)); Changed(nameof(StatusBrush)); }
    }

    public string Plain { get; private set; } = "";
    public string Merged { get; private set; } = "";
    private string? _userText;
    public string? UserText   // what the user typed over the result
    {
        get => _userText;
        set { if (_userText == value) return; bool was = _userText != null; _userText = value; if (was != (value != null)) Changed(nameof(StatusLabel)); }
    }
    public string? Error { get; private set; }
    public List<OcrBox> Boxes { get; private set; } = new();
    public List<string> Images { get; private set; } = new();   // one picture per frame, as the OCR saw it
    private int _lines, _low, _frames, _width, _height;
    private double _seconds;
    private string _engine = "";

    public void SetResult(JsonObject r)
    {
        _frames = r["frames"]?.GetValue<int>() ?? 1;
        Plain = Pages(r["text"]?.GetValue<string>() ?? "");
        Merged = Pages(r["merged"]?.GetValue<string>() ?? "");
        _lines = r["lines"]?.AsArray().Count ?? 0;
        _low = r["lowConfidence"]?.GetValue<int>() ?? 0;
        _width = r["width"]?.GetValue<int>() ?? 0;
        _height = r["height"]?.GetValue<int>() ?? 0;
        _seconds = r["seconds"]?.GetValue<double>() ?? 0;
        _engine = r["engine"]?.GetValue<string>() ?? "";
        Images = r["images"]?.AsArray().Select(n => n!.GetValue<string>()).ToList() ?? new List<string> { FullPath };
        Boxes = r["lines"]?.AsArray().Select(n => new OcrBox(
            n!["frame"]?.GetValue<int>() ?? 1, n["text"]?.GetValue<string>() ?? "",
            n["x"]!.GetValue<double>(), n["y"]!.GetValue<double>(), n["w"]!.GetValue<double>(), n["h"]!.GetValue<double>(),
            n["confidence"]?.GetValue<double>() ?? -1)).ToList() ?? new List<OcrBox>();
        UserText = null;
        Error = null;
        State = OcrState.Done;
    }

    /// <summary>Windows line breaks; a multi-page TIFF's pages separated by a marked line.</summary>
    private string Pages(string text)
    {
        var pages = text.Replace("\r\n", "\n").Split('\f');
        var body = pages.Length == 1
            ? pages[0]
            : string.Join("\n\n", pages.Select((p, i) => $"──── 第 {i + 1} 頁 ────\n{p}"));
        return body.Replace("\n", "\r\n");
    }

    public void Fail(string message)
    {
        Error = message;
        State = OcrState.Failed;
    }

    public void Reset()
    {
        UserText = null;
        Boxes = new();
        Error = null;
        State = OcrState.Pending;
    }

    public string Display(bool merged) => UserText ?? (merged ? Merged : Plain);

    public string TxtName => (IsClip ? Name.Replace(":", "") : Path.GetFileNameWithoutExtension(FullPath)) + ".txt";

    public string StatusLabel => State switch
    {
        OcrState.Pending => "等待辨識",
        OcrState.Running => "辨識中…",
        OcrState.Done => _lines == 0 ? "沒有辨識到文字" : $"{_lines} 行" + (_low > 0 ? $"，{_low} 行待確認" : "") + (UserText != null ? "，已修改" : ""),
        OcrState.Failed => "失敗：" + Error,
        OcrState.Cancelled => "已取消（按「重新辨識」繼續）",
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
        OcrState.Running => Cyan,
        OcrState.Done => _low > 0 || _lines == 0 ? Amber : Green,
        OcrState.Failed => Red,
        _ => Muted,
    };

    public string Summary() =>
        $"{_width}×{_height} px" + (_frames > 1 ? $"，{_frames} 頁" : "") + $"，{_lines} 行，{_seconds:0.0} 秒" +
        (_engine.Length > 0 ? $"（{_engine}）" : "") + (_low > 0 ? $"，{_low} 行信心偏低" : "") + (_lines == 0 ? "，沒有辨識到文字" : "");

    // ---- pictures ----
    private BitmapSource? _thumb;
    public BitmapSource? Thumb => _thumb ??= Load(96);

    private BitmapSource? Load(int width)
    {
        try
        {
            int natural;
            using (var probe = File.OpenRead(FullPath))
                natural = BitmapFrame.Create(probe, BitmapCreateOptions.DelayCreation, BitmapCacheOption.None).PixelWidth;
            // read through a stream: a path with # or % in it is not a valid Uri
            using var fs = File.OpenRead(FullPath);
            var bmp = new BitmapImage();
            bmp.BeginInit();
            bmp.CacheOption = BitmapCacheOption.OnLoad;   // the file is released at once (it can be renamed or deleted)
            bmp.CreateOptions = BitmapCreateOptions.IgnoreColorProfile;
            bmp.StreamSource = fs;
            if (natural > width) bmp.DecodePixelWidth = width;   // never scale a small picture up
            bmp.EndInit();
            bmp.Freeze();
            return bmp;
        }
        catch (Exception ex) when (ex is IOException or NotSupportedException or FileFormatException or UnauthorizedAccessException or ArgumentException or InvalidOperationException)
        {
            return null;   // WebP without the Windows codec, a damaged file: the engine may still read it
        }
    }

    public event PropertyChangedEventHandler? PropertyChanged;
    private void Changed([CallerMemberName] string? name = null) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
