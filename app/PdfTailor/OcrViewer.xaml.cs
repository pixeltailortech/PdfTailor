using System.Collections.ObjectModel;
using System.Collections.Specialized;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Shapes = System.Windows.Shapes;

namespace PdfTailor;

/// <summary>
/// One picture at full size with a box on every line the OCR read. Clicking a box (or
/// dragging a rectangle over several) puts their text in the side pane and, by default,
/// straight on the clipboard: most people only want one number or name out of a picture.
/// The whole text is one click away ("全文").
/// </summary>
public partial class OcrViewer : Window
{
    private readonly MainWindow _main;
    private readonly ObservableCollection<OcrItem> _items;
    private OcrItem? _item;
    private int _frame;   // 0-based
    private readonly List<(OcrBox Box, Shapes.Rectangle Shape)> _shapes = new();
    private readonly HashSet<OcrBox> _sel = new();
    private List<OcrBox> _matches = new();
    private int _matchAt = -1;
    private double _zoom = 1;
    private bool _fit = true, _syncing;

    private static readonly SolidColorBrush Plain = Frozen(0x5D, 0x7B, 0xA3), Cyan = Frozen(0x28, 0xD7, 0xFF),
        Amber = Frozen(0xF5, 0xB9, 0x41), SelFill = Frozen(0x28, 0xD7, 0xFF, 0x38), HitFill = Frozen(0xF5, 0xB9, 0x41, 0x55),
        Clear = Frozen(0, 0, 0, 0), BandFill = Frozen(0x28, 0xD7, 0xFF, 0x22);

    private static SolidColorBrush Frozen(byte r, byte g, byte b, byte a = 255)
    {
        var br = new SolidColorBrush(Color.FromArgb(a, r, g, b));
        br.Freeze();
        return br;
    }

    public OcrViewer(MainWindow main, ObservableCollection<OcrItem> items, OcrItem start, bool merged)
    {
        InitializeComponent();
        _main = main;
        _items = items;
        MergeBox.IsChecked = merged;
        _items.CollectionChanged += OnItemsChanged;
        Loaded += (_, _) => Dispatcher.BeginInvoke(FitWidth, System.Windows.Threading.DispatcherPriority.Loaded);
        ShowItem(start);
    }

    // ================================================================ which picture
    public void ShowItem(OcrItem item)
    {
        if (_item != null) _item.PropertyChanged -= OnItemChanged;
        _item = item;
        _item.PropertyChanged += OnItemChanged;
        _frame = 0;
        _sel.Clear();
        _fit = true;
        Load();
    }

    private void OnItemChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName == nameof(OcrItem.State)) Dispatcher.BeginInvoke(Load);
    }

    private void OnItemsChanged(object? sender, NotifyCollectionChangedEventArgs e)
    {
        if (_item == null || _items.Contains(_item)) { UpdateNav(); return; }
        if (_items.Count == 0) { Close(); return; }
        int at = Math.Clamp(e.OldStartingIndex, 0, _items.Count - 1);
        ShowItem(_items[at]);
    }

    private void UpdateNav()
    {
        int i = _item == null ? -1 : _items.IndexOf(_item);
        PrevItem.IsEnabled = i > 0;
        NextItem.IsEnabled = i >= 0 && i < _items.Count - 1;
    }

    private void Step(int dir)
    {
        if (_item == null) return;
        int i = _items.IndexOf(_item) + dir;
        if (i >= 0 && i < _items.Count) ShowItem(_items[i]);
    }

    private void OnPrevItem(object sender, RoutedEventArgs e) => Step(-1);
    private void OnNextItem(object sender, RoutedEventArgs e) => Step(+1);

    private void OnPrevFrame(object sender, RoutedEventArgs e) => StepFrame(-1);
    private void OnNextFrame(object sender, RoutedEventArgs e) => StepFrame(+1);

    private void StepFrame(int dir)
    {
        if (_item == null) return;
        int f = _frame + dir;
        if (f < 0 || f >= Math.Max(1, _item.Images.Count)) return;
        _frame = f;
        _sel.Clear();
        Load();
    }

    /// <summary>(Re)draws the current picture and its boxes.</summary>
    private void Load()
    {
        var item = _item;
        if (item == null) return;
        UpdateNav();
        Title = $"圖片轉文字 — {item.Name}";
        ItemName.Text = item.Name;
        ItemInfo.Text = item.State == OcrState.Done ? item.Summary() : item.StatusLabel;

        var images = item.Images.Count > 0 ? item.Images : new List<string> { item.FullPath };
        _frame = Math.Clamp(_frame, 0, images.Count - 1);
        FramePanel.Visibility = images.Count > 1 ? Visibility.Visible : Visibility.Collapsed;
        FrameLabel.Text = $"第 {_frame + 1} / {images.Count} 頁";

        var bmp = LoadPicture(images[_frame]);
        Pic.Source = bmp;
        double w = bmp?.PixelWidth ?? 800, h = bmp?.PixelHeight ?? 600;
        Pic.Width = w; Pic.Height = h;
        Boxes.Width = w; Boxes.Height = h;

        Busy.Visibility = item.State is OcrState.Pending or OcrState.Running ? Visibility.Visible : Visibility.Collapsed;
        BusyText.Text = item.State == OcrState.Pending ? "等待辨識…" : "辨識中…";
        if (item.State == OcrState.Failed) Status.Text = "辨識失敗：" + item.Error;

        DrawBoxes();
        ShowFull();
        UpdateSelection(copy: false);
        Search();
        if (_fit) Dispatcher.BeginInvoke(FitWidth, System.Windows.Threading.DispatcherPriority.Loaded);
    }

    private static BitmapSource? LoadPicture(string path)
    {
        try
        {
            using var fs = File.OpenRead(path);   // a stream: paths with # or % are not valid Uris
            var bmp = new BitmapImage();
            bmp.BeginInit();
            bmp.CacheOption = BitmapCacheOption.OnLoad;
            bmp.CreateOptions = BitmapCreateOptions.IgnoreColorProfile;
            bmp.StreamSource = fs;
            bmp.EndInit();
            bmp.Freeze();
            return bmp;
        }
        catch (Exception ex) when (ex is IOException or NotSupportedException or FileFormatException or UnauthorizedAccessException or ArgumentException or InvalidOperationException)
        {
            return null;
        }
    }

    // ================================================================ boxes
    private Shapes.Rectangle? _band;
    private Point _bandStart;

    private IEnumerable<OcrBox> FrameBoxes => _item?.Boxes.Where(b => b.Frame == _frame + 1) ?? Enumerable.Empty<OcrBox>();

    private void DrawBoxes()
    {
        Boxes.Children.Clear();
        _shapes.Clear();
        _band = null;
        foreach (var b in FrameBoxes)
        {
            var r = new Shapes.Rectangle
            {
                Width = Math.Max(2, b.W + 4), Height = Math.Max(2, b.H + 4), RadiusX = 3, RadiusY = 3,
                Cursor = Cursors.Hand, Tag = b,
                ToolTip = b.Low ? $"{b.Text}\n（辨識信心 {b.Confidence:0}%，請對照原圖）" : b.Text,
            };
            Canvas.SetLeft(r, b.X - 2);
            Canvas.SetTop(r, b.Y - 2);
            r.MouseLeftButtonDown += OnBoxDown;
            r.MouseEnter += (_, _) => { if (!_sel.Contains(b)) r.Stroke = Cyan; };
            r.MouseLeave += (_, _) => StyleBox(b, r);
            Boxes.Children.Add(r);
            _shapes.Add((b, r));
        }
        RestyleAll();
    }

    private void RestyleAll()
    {
        foreach (var (b, r) in _shapes) StyleBox(b, r);
    }

    private void StyleBox(OcrBox b, Shapes.Rectangle r)
    {
        bool sel = _sel.Contains(b), hit = _matches.Contains(b);
        double k = 1 / Math.Max(0.05, _zoom);   // keep the outline the same width on screen at every zoom
        r.Stroke = sel ? Cyan : hit ? Amber : b.Low ? Amber : Plain;
        r.StrokeThickness = (sel ? 2.2 : hit ? 1.8 : 1.2) * k;
        r.StrokeDashArray = b.Low && !sel && !hit ? new DoubleCollection { 3, 2 } : null;
        r.Fill = sel ? SelFill : hit ? HitFill : Clear;
        r.Opacity = sel || hit || b.Low ? 1 : 0.7;
    }

    private void OnBoxDown(object sender, MouseButtonEventArgs e)
    {
        if (sender is not Shapes.Rectangle { Tag: OcrBox b }) return;
        e.Handled = true;   // not the start of a drag-select on the canvas
        var mods = Keyboard.Modifiers;
        if ((mods & ModifierKeys.Control) != 0)
        {
            if (!_sel.Remove(b)) _sel.Add(b);
        }
        else if ((mods & ModifierKeys.Shift) != 0) _sel.Add(b);
        else { _sel.Clear(); _sel.Add(b); }
        RestyleAll();
        UpdateSelection(copy: true);
    }

    private void OnCanvasDown(object sender, MouseButtonEventArgs e)
    {
        _bandStart = e.GetPosition(Boxes);
        _band = new Shapes.Rectangle
        {
            Stroke = Cyan, Fill = BandFill, StrokeThickness = 1 / Math.Max(0.05, _zoom),
            StrokeDashArray = new DoubleCollection { 4, 3 }, IsHitTestVisible = false,
        };
        Canvas.SetLeft(_band, _bandStart.X);
        Canvas.SetTop(_band, _bandStart.Y);
        Boxes.Children.Add(_band);
        Boxes.CaptureMouse();
        e.Handled = true;
    }

    private void OnCanvasMove(object sender, MouseEventArgs e)
    {
        if (_band == null || e.LeftButton != MouseButtonState.Pressed) return;
        var p = e.GetPosition(Boxes);
        Canvas.SetLeft(_band, Math.Min(p.X, _bandStart.X));
        Canvas.SetTop(_band, Math.Min(p.Y, _bandStart.Y));
        _band.Width = Math.Abs(p.X - _bandStart.X);
        _band.Height = Math.Abs(p.Y - _bandStart.Y);
    }

    private void OnCanvasUp(object sender, MouseButtonEventArgs e)
    {
        if (_band == null) return;
        Boxes.ReleaseMouseCapture();
        var p = e.GetPosition(Boxes);
        var rect = new Rect(_bandStart, p);
        Boxes.Children.Remove(_band);
        _band = null;
        bool add = (Keyboard.Modifiers & (ModifierKeys.Control | ModifierKeys.Shift)) != 0;
        if (!add) _sel.Clear();
        if (rect.Width * _zoom >= 4 || rect.Height * _zoom >= 4)
        {
            foreach (var b in FrameBoxes)
                if (rect.IntersectsWith(new Rect(b.X, b.Y, b.W, b.H))) _sel.Add(b);
        }
        RestyleAll();
        UpdateSelection(copy: _sel.Count > 0);
    }

    private void OnSelectAll(object sender, RoutedEventArgs e) => SelectAll();

    private void SelectAll()
    {
        _sel.Clear();
        foreach (var b in FrameBoxes) _sel.Add(b);
        RestyleAll();
        UpdateSelection(copy: false);
    }

    /// <summary>Shows the selected lines in reading order; copies them when asked to.</summary>
    private void UpdateSelection(bool copy)
    {
        var text = OcrBox.JoinInReadingOrder(_sel);
        _syncing = true;
        SelText.Text = text;
        _syncing = false;
        CopySelButton.IsEnabled = text.Length > 0;
        SelInfo.Text = _sel.Count == 0
            ? (_item?.State == OcrState.Done && !FrameBoxes.Any() ? "這張圖片沒有辨識到文字。" : "點圖片上的文字框；拖曳可框選多行，Ctrl+點選可加選。")
            : $"已選取 {_sel.Count} 行" + (_sel.Any(b => b.Low) ? "（含信心偏低的行，請對照原圖）" : "");
        if (copy && AutoCopyBox.IsChecked == true && text.Length > 0 && ClipText.Set(text))
            Status.Text = "已複製：" + (text.Length > 60 ? text[..60].Replace("\r\n", " ") + "…" : text.Replace("\r\n", " "));
    }

    private void OnCopySel(object sender, RoutedEventArgs e) => CopySelection();

    private void CopySelection()
    {
        // a part of the text picked in the box wins over the whole selection
        var text = SelText.SelectionLength > 0 ? SelText.SelectedText : SelText.Text;
        if (text.Length > 0 && ClipText.Set(text)) Status.Text = $"已複製 {text.Length} 個字。";
    }

    // ================================================================ search
    private void OnSearchChanged(object sender, TextChangedEventArgs e)
    {
        SearchHint.Visibility = SearchBox.Text.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        Search();
        if (_matches.Count > 0) { _matchAt = -1; NextMatch(); }
    }

    private void Search()
    {
        var q = Squash(SearchBox.Text);
        _matches = q.Length == 0 ? new List<OcrBox>() : FrameBoxes.Where(b => Squash(b.Text).Contains(q, StringComparison.OrdinalIgnoreCase)).ToList();
        _matchAt = -1;
        SearchCount.Text = q.Length == 0 ? "" : _matches.Count == 0 ? "找不到" : $"{_matches.Count} 筆";
        RestyleAll();
    }

    /// <summary>OCR puts spaces where the print has none ("Read · Est. 2m"): compare without them.</summary>
    private static string Squash(string s) => new string(s.Where(c => !char.IsWhiteSpace(c)).ToArray());

    private void OnSearchKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter) { e.Handled = true; NextMatch((Keyboard.Modifiers & ModifierKeys.Shift) != 0 ? -1 : 1); }
        else if (e.Key == Key.Escape && SearchBox.Text.Length > 0) { e.Handled = true; SearchBox.Text = ""; }
    }

    private void NextMatch(int dir = 1)
    {
        if (_matches.Count == 0) return;
        _matchAt = (_matchAt + dir + _matches.Count) % _matches.Count;
        var b = _matches[_matchAt];
        _sel.Clear();
        _sel.Add(b);
        RestyleAll();
        UpdateSelection(copy: false);
        SearchCount.Text = $"{_matchAt + 1} / {_matches.Count}";
        var shape = _shapes.FirstOrDefault(s => ReferenceEquals(s.Box, b)).Shape;
        shape?.BringIntoView(new Rect(-80, -80, shape.Width + 160, shape.Height + 160));
    }

    // ================================================================ zoom
    private void SetZoom(double z, bool fit = false)
    {
        _zoom = Math.Clamp(z, 0.1, 4.0);
        _fit = fit;
        Zoom.ScaleX = Zoom.ScaleY = _zoom;
        ZoomLabel.Text = $"{_zoom * 100:0}%";
        RestyleAll();
    }

    private void FitWidth()
    {
        if (Pic.Width is not > 0 || Scroll.ViewportWidth <= 0) return;
        // small screenshots are shown up to twice their size; large pictures shrink to the window
        SetZoom(Math.Min(2.0, (Scroll.ViewportWidth - 48) / Pic.Width), fit: true);
    }

    private void OnZoomFit(object sender, RoutedEventArgs e) => FitWidth();
    private void OnZoomActual(object sender, RoutedEventArgs e) => SetZoom(1);
    private void OnZoomIn(object sender, RoutedEventArgs e) => SetZoom(_zoom * 1.25);
    private void OnZoomOut(object sender, RoutedEventArgs e) => SetZoom(_zoom / 1.25);

    private void OnWheel(object sender, MouseWheelEventArgs e)
    {
        if ((Keyboard.Modifiers & ModifierKeys.Control) == 0) return;
        e.Handled = true;
        SetZoom(_zoom * (e.Delta > 0 ? 1.15 : 1 / 1.15));
    }

    private void OnSizeChanged(object sender, SizeChangedEventArgs e)
    {
        if (_fit && IsLoaded) Dispatcher.BeginInvoke(FitWidth, System.Windows.Threading.DispatcherPriority.Loaded);
    }

    // ================================================================ whole text
    private void OnFullToggle(object sender, RoutedEventArgs e)
    {
        bool on = FullToggle.IsChecked == true;
        FullPane.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        FullRow.Height = on ? new GridLength(1.6, GridUnitType.Star) : new GridLength(0);
        SelRow.Height = new GridLength(1, GridUnitType.Star);
        FullToggle.Content = on ? "全文 ▾" : "全文 ▸";
        if (_fit) Dispatcher.BeginInvoke(FitWidth, System.Windows.Threading.DispatcherPriority.Loaded);
    }

    private bool Merged => MergeBox.IsChecked == true;

    private void ShowFull()
    {
        _syncing = true;
        FullText.Text = _item?.State == OcrState.Done ? _item.Display(Merged) : "";
        FullText.IsEnabled = _item?.State == OcrState.Done;
        _syncing = false;
    }

    private void OnMergeToggled(object sender, RoutedEventArgs e)
    {
        _main.SetOcrMerged(Merged);
        ShowFull();
    }

    private void OnFullTextChanged(object sender, TextChangedEventArgs e)
    {
        if (_syncing || _item is not { State: OcrState.Done }) return;
        _item.UserText = FullText.Text;
    }

    private void OnCopyFull(object sender, RoutedEventArgs e)
    {
        if (_item is not { State: OcrState.Done }) return;
        var text = FullText.SelectionLength > 0 ? FullText.SelectedText : _item.Display(Merged);
        if (text.Length > 0 && ClipText.Set(text)) Status.Text = $"已複製全文（{text.Length} 個字）。";
    }

    private void OnSaveFull(object sender, RoutedEventArgs e)
    {
        if (_item is { State: OcrState.Done }) _main.SaveOcrItemAs(_item, this, Merged);
    }

    public void SetMerged(bool merged)
    {
        if (MergeBox.IsChecked == merged) return;
        MergeBox.IsChecked = merged;
        ShowFull();
    }

    // ================================================================ keys
    private void OnKey(object sender, KeyEventArgs e)
    {
        bool ctrl = (Keyboard.Modifiers & ModifierKeys.Control) != 0;
        bool typing = Keyboard.FocusedElement is TextBox;
        if (ctrl && e.Key == Key.F) { e.Handled = true; SearchBox.Focus(); SearchBox.SelectAll(); return; }
        if (ctrl && e.Key == Key.S) { e.Handled = true; OnSaveFull(this, e); return; }
        if (ctrl && e.Key == Key.D0) { e.Handled = true; FitWidth(); return; }
        if (ctrl && e.Key == Key.D1) { e.Handled = true; SetZoom(1); return; }
        if (ctrl && (e.Key == Key.OemPlus || e.Key == Key.Add)) { e.Handled = true; SetZoom(_zoom * 1.25); return; }
        if (ctrl && (e.Key == Key.OemMinus || e.Key == Key.Subtract)) { e.Handled = true; SetZoom(_zoom / 1.25); return; }
        if (ctrl && e.Key == Key.V && !typing) { e.Handled = true; _main.PasteFromViewer(); return; }
        if (typing && !ReferenceEquals(Keyboard.FocusedElement, SelText) || typing && SelText.SelectionLength > 0) return;
        if (ctrl && e.Key == Key.C) { e.Handled = true; CopySelection(); return; }
        if (ctrl && e.Key == Key.A && !typing) { e.Handled = true; SelectAll(); return; }
        if (typing) return;
        if (e.Key == Key.PageDown || e.Key == Key.Right && ctrl) { e.Handled = true; Step(+1); return; }
        if (e.Key == Key.PageUp || e.Key == Key.Left && ctrl) { e.Handled = true; Step(-1); return; }
        if (e.Key == Key.Escape)
        {
            e.Handled = true;
            if (_sel.Count > 0) { _sel.Clear(); RestyleAll(); UpdateSelection(copy: false); }
            else Close();
        }
    }

    private void OnClosed(object? sender, EventArgs e)
    {
        _items.CollectionChanged -= OnItemsChanged;
        if (_item != null) _item.PropertyChanged -= OnItemChanged;
        _main.OcrViewerClosed(this);
    }
}

/// <summary>One recognised line: where it is on its frame (picture pixels) and what it says.</summary>
public sealed record OcrBox(int Frame, string Text, double X, double Y, double W, double H, double Confidence)
{
    public bool Low => Confidence >= 0 && Confidence < 80;

    /// <summary>Lines top to bottom; boxes side by side on one row joined with a tab when far
    /// apart (table cells), with a space between words, or directly between Chinese characters.</summary>
    public static string JoinInReadingOrder(IEnumerable<OcrBox> boxes)
    {
        var list = boxes.OrderBy(b => b.Frame).ThenBy(b => b.Y + b.H / 2).ThenBy(b => b.X).ToList();
        var rows = new List<List<OcrBox>>();
        foreach (var b in list)
        {
            var row = rows.Count > 0 ? rows[^1] : null;
            if (row != null && row[0].Frame == b.Frame)
            {
                double top = row.Max(r => r.Y), bottom = row.Min(r => r.Y + r.H);
                double overlap = Math.Min(bottom, b.Y + b.H) - Math.Max(top, b.Y);
                if (overlap >= 0.5 * Math.Min(row.Min(r => r.H), b.H)) { row.Add(b); continue; }
            }
            rows.Add(new List<OcrBox> { b });
        }
        var sb = new StringBuilder();
        foreach (var row in rows)
        {
            if (sb.Length > 0) sb.Append("\r\n");
            OcrBox? prev = null;
            foreach (var b in row.OrderBy(r => r.X))
            {
                var t = b.Text.Trim();
                if (prev != null)
                {
                    double gap = b.X - (prev.X + prev.W);
                    if (gap > 1.8 * Math.Max(b.H, prev.H)) sb.Append('\t');
                    else if (sb.Length > 0 && t.Length > 0 && !IsWide(sb[^1]) && !IsWide(t[0])) sb.Append(' ');
                }
                sb.Append(t);
                prev = b;
            }
        }
        return sb.ToString();
    }

    private static bool IsWide(char c) => c >= 0x2E80 && c <= 0x9FFF || c >= 0xAC00 && c <= 0xD7AF || c >= 0xF900 && c <= 0xFAFF || c >= 0xFF00 && c <= 0xFFEF || c >= 0x3000 && c <= 0x303F;
}

/// <summary>The clipboard, retried while another program holds it.</summary>
internal static class ClipText
{
    public static bool Set(string text)
    {
        for (int i = 0; i < 5; i++)
        {
            try { Clipboard.SetDataObject(text, true); return true; }
            catch (COMException) { Thread.Sleep(80); }
        }
        return false;
    }
}
