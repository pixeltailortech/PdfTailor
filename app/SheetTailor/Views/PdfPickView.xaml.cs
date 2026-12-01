using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using SheetTailor.Models;

namespace SheetTailor.Views;

/// <summary>
/// Choosing what to read of a PDF: thumbnails, a page number box for large files, and the page
/// itself to drag a rectangle on. The engine draws the pages; it does not keep the file open.
/// </summary>
public partial class PdfPickView : UserControl
{
    private readonly Dictionary<int, Rect> _regions = new(); // what was dragged on each page
    private List<PageThumb> _thumbs = new();
    private CancellationTokenSource? _preview;
    private int _file;      // changes with the file, so a late picture of the old one is dropped
    private int _page;      // the page on screen
    private bool _loading, _paused;

    public PdfPickView()
    {
        InitializeComponent();
        Sheet.RegionChanged += OnRegion;
    }

    public EngineClient? Engine { get; set; }
    public string FilePath { get; private set; } = "";
    public bool HasFile => _thumbs.Count > 0;

    /// <summary>Read this: file, page, rectangle in points (null: the whole page).</summary>
    public event Action<string, int, Rect?>? Recognise;
    /// <summary>A page could not be drawn.</summary>
    public event Action<string>? Problem;

    /// <summary>No pictures are asked for while the engine is reading a table.</summary>
    public bool Paused
    {
        get => _paused;
        set
        {
            _paused = value;
            if (value) return;
            LoadThumbnails();
            if (HasFile && Sheet.IsVisible) ShowPreview();
        }
    }

    /// <summary>Takes a PDF. Throws <see cref="EngineException"/> when it cannot be read, and
    /// then keeps what it showed before.</summary>
    public async Task Open(string path)
    {
        var result = await Engine!.CallAsync("tablePdfInfo", new JsonObject { ["path"] = path });
        var thumbs = (result?["pages"] as JsonArray)?.OfType<JsonObject>()
            .Select(p => new PageThumb(CellView.Number(p["page"]), CellView.Real(p["width"]), CellView.Real(p["height"])))
            .ToList() ?? new List<PageThumb>();
        if (thumbs.Count == 0) throw new EngineException("user", "這份 PDF 沒有任何頁面。");
        _file++;
        _page = 0;
        _regions.Clear();
        _thumbs = thumbs;
        FilePath = path;
        FileText.Text = Path.GetFileName(path);
        FileText.ToolTip = path;
        CountText.Text = $"／ {thumbs.Count} 頁";
        Pages.ItemsSource = thumbs;
        Pages.SelectedIndex = 0;
        Pages.ScrollIntoView(thumbs[0]);
        _ = Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(LoadThumbnails));
    }

    public void FocusPages() =>
        Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() =>
            (Pages.ItemContainerGenerator.ContainerFromIndex(Pages.SelectedIndex) as ListBoxItem)?.Focus()));

    // ================================================================ keys the window passes on
    public bool TypingPage => PageBox.IsKeyboardFocused;

    public void Start() => OnRecognise(this, new RoutedEventArgs());

    public void ClearRegion() => Sheet.ClearRegion();

    public void Turn(int by) => Jump(_page + by);

    private void Jump(int page)
    {
        if (!HasFile) return;
        var index = Math.Clamp(page, 1, _thumbs.Count) - 1;
        Pages.SelectedIndex = index;
        Pages.ScrollIntoView(_thumbs[index]);
        PageBox.Text = (index + 1).ToString();
    }

    private void OnPrevious(object sender, RoutedEventArgs e) => Turn(-1);

    private void OnNextPage(object sender, RoutedEventArgs e) => Turn(1);

    private void OnPageBoxKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            // full-width digits are what a Chinese input method may give
            var typed = new string(PageBox.Text.Trim().Select(c => c is >= '０' and <= '９' ? (char)(c - '０' + '0') : c).ToArray());
            Jump(int.TryParse(typed, out var page) ? page : _page);
            PageBox.SelectAll();
        }
        else if (e.Key == Key.Escape) PageBox.Text = _page.ToString();
        else return;
        e.Handled = true;
    }

    private void OnPageBoxLeft(object sender, KeyboardFocusChangedEventArgs e) =>
        PageBox.Text = _page > 0 ? _page.ToString() : "";

    // ================================================================ the page on screen
    private void OnPageChosen(object sender, SelectionChangedEventArgs e)
    {
        if (Pages.SelectedItem is not PageThumb thumb) return;
        _page = 0; // the rectangle announced while changing belongs to neither page
        Sheet.Show(new Size(thumb.PageWidth, thumb.PageHeight),
            _regions.TryGetValue(thumb.Page, out var region) ? region : (Rect?)null);
        _page = thumb.Page;
        PageBox.Text = _page.ToString();
        PreviousButton.IsEnabled = _page > 1;
        NextPageButton.IsEnabled = _page < _thumbs.Count;
        ShowPreview();
    }

    private async void ShowPreview()
    {
        _preview?.Cancel();
        if (Pages.SelectedItem is not PageThumb thumb || _paused) return;
        var cancel = _preview = new CancellationTokenSource();
        var file = _file;
        // about 1600 pixels along the longer side: sharp enough on a large screen
        var dpi = Math.Clamp(1600 * 72 / Math.Max(1, Math.Max(thumb.PageWidth, thumb.PageHeight)), 36, 200);
        var picture = await Render(thumb.Page, dpi, cancel.Token);
        if (file == _file && !cancel.IsCancellationRequested && picture != null) Sheet.SetPicture(picture);
    }

    private void OnRegion()
    {
        if (_page > 0)
        {
            if (Sheet.Region is { } region) _regions[_page] = region;
            else _regions.Remove(_page);
        }
        var chosen = Sheet.Region != null;
        RecogniseButton.Content = chosen ? "辨識框選範圍" : "辨識整頁";
        ClearButton.IsEnabled = chosen;
    }

    private void OnClear(object sender, RoutedEventArgs e) => Sheet.ClearRegion();

    private void OnRecognise(object sender, RoutedEventArgs e)
    {
        if (HasFile && _page > 0) Recognise?.Invoke(FilePath, _page, Sheet.Region);
    }

    // ================================================================ pictures
    private void OnShownChanged(object sender, DependencyPropertyChangedEventArgs e)
    {
        if ((bool)e.NewValue) _ = Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(LoadThumbnails));
    }

    private void OnPagesScrolled(object sender, ScrollChangedEventArgs e) => LoadThumbnails();

    /// <summary>One at a time, for the thumbnails that are on screen now.</summary>
    private async void LoadThumbnails()
    {
        if (_loading || Engine == null) return;
        _loading = true;
        var file = _file;
        try
        {
            while (!_paused && file == _file && IsVisible)
            {
                var next = _thumbs.FirstOrDefault(t => t.Picture == null && !t.Failed
                    && Pages.ItemContainerGenerator.ContainerFromItem(t) != null);
                if (next == null) break;
                var picture = await Render(next.Page, Math.Clamp(next.Width * 1.5 * 72 / next.PageWidth, 12, 72), default);
                if (file != _file) break;
                if (picture == null) next.Failed = true;
                else next.Picture = picture;
            }
        }
        finally { _loading = false; }
        if (file != _file) LoadThumbnails(); // another file was opened meanwhile
    }

    private async Task<BitmapSource?> Render(int page, double dpi, CancellationToken cancel)
    {
        try
        {
            var args = new JsonObject { ["path"] = FilePath, ["pages"] = new JsonArray(page), ["dpi"] = dpi };
            var result = await Engine!.CallAsync("tablePdfRender", args, cancel);
            var made = (result?["images"] as JsonArray)?.OfType<JsonObject>().FirstOrDefault();
            return SourceView.Load(CellView.Str(made?["path"]));
        }
        catch (EngineException ex)
        {
            if (ex.Code != "cancelled") Problem?.Invoke(ex.Message);
            return null;
        }
    }
}

/// <summary>A page in the list at the side.</summary>
public sealed class PageThumb : INotifyPropertyChanged
{
    private BitmapSource? _picture;

    public PageThumb(int page, double pageWidth, double pageHeight)
    {
        Page = page;
        PageWidth = Math.Max(1, pageWidth);
        PageHeight = Math.Max(1, pageHeight);
        // at most 120 wide and 170 tall, in the shape of the page
        var k = Math.Min(120 / PageWidth, 170 / PageHeight);
        Width = PageWidth * k;
        Height = PageHeight * k;
    }

    public int Page { get; }
    public double PageWidth { get; }
    public double PageHeight { get; }
    public double Width { get; }
    public double Height { get; }
    public string Label => $"第 {Page} 頁";
    public bool Failed { get; set; }

    public BitmapSource? Picture
    {
        get => _picture;
        set
        {
            _picture = value;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(Picture)));
        }
    }

    public event PropertyChangedEventHandler? PropertyChanged;
}
