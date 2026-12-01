using System;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using SheetTailor.Models;

namespace SheetTailor.Views;

/// <summary>
/// The original picture with the table's boxes drawn on it. A click selects the cell in the
/// grid; dragging moves the picture. It lives inside a ScrollViewer (<see cref="Host"/>).
/// </summary>
public sealed class SourceView : FrameworkElement
{
    private BitmapSource? _picture;
    private string _path = "";
    private SheetDoc? _doc;
    private int _row, _col;
    private int _page = -1; // of a merged table: the picture on screen
    private double _zoom = 1;
    private Point _pressed, _scrolled;
    private bool _down, _dragging;

    public SourceView() => RenderOptions.SetBitmapScalingMode(this, BitmapScalingMode.HighQuality);

    public ScrollViewer? Host { get; set; }

    /// <summary>The user clicked a cell on the picture: row, column.</summary>
    public event Action<int, int>? CellClicked;

    /// <summary>Another picture is on screen: where it came from, empty for a table of one picture.</summary>
    public event Action<string>? PageShown;

    /// <summary>Picture pixels to screen units.</summary>
    public double Zoom
    {
        get => _zoom;
        set
        {
            _zoom = Math.Clamp(value, 0.1, 6);
            InvalidateMeasure();
            InvalidateVisual();
        }
    }

    public void Show(SheetDoc? doc)
    {
        _doc = doc;
        _row = _col = 0;
        _page = doc is { Paged: true } ? Math.Max(0, doc.PageOf(0)) : -1;
        if (Use(doc?.ImageOf(_page) ?? ""))
            // after the layout pass, when the size of the host is known
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(FitWidth));
        Announce();
        InvalidateVisual();
    }

    /// <summary>Loads a picture unless it is the one already there. True when it changed.</summary>
    private bool Use(string path)
    {
        if (path == _path && _picture != null) return false;
        _path = path;
        _picture = Load(path);
        InvalidateMeasure();
        return true;
    }

    private void Announce() =>
        PageShown?.Invoke(_doc is { Paged: true } && _page >= 0 && _page < _doc.Pages.Count ? _doc.Pages[_page].Label : "");

    /// <summary>The table changed (a cell was edited or confirmed): draw the boxes again.</summary>
    public void Refresh() => InvalidateVisual();

    public void Select(int row, int col)
    {
        _row = row;
        _col = col;
        var page = _doc is { Paged: true } ? _doc.PageOf(row) : -1;
        if (page >= 0 && page != _page)
        {
            _page = page;
            if (Use(_doc!.ImageOf(page)))
            {
                Host?.UpdateLayout();
                FitWidth();
                Host?.UpdateLayout(); // the new size has to be known before scrolling to the cell
            }
            Announce();
        }
        InvalidateVisual();
        var cell = _doc?.At(row, col);
        if (cell == null || cell.Box.Width <= 0 || !Shows(cell)) return;
        var area = OnScreen(cell.Box);
        area.Inflate(24, 24);
        BringIntoView(area);
    }

    /// <summary>Whether the cell is on the picture shown (a merged table has several).</summary>
    private bool Shows(CellView cell) => _doc is not { Paged: true } || _doc.PageOf(cell.Row) == _page;

    public void FitWidth()
    {
        if (_picture == null || Host == null || Host.ActualWidth <= 40) return;
        var width = Host.ActualWidth - 4;
        var zoom = width / _picture.PixelWidth;
        if (_picture.PixelHeight * zoom > Host.ActualHeight)
            zoom = (width - SystemParameters.VerticalScrollBarWidth) / _picture.PixelWidth;
        Zoom = Math.Min(zoom, 3);
        Host.ScrollToHorizontalOffset(0);
        Host.ScrollToVerticalOffset(0);
    }

    /// <summary>A picture file, read whole so the file is not kept open; null when it cannot be.</summary>
    internal static BitmapSource? Load(string path)
    {
        if (path.Length == 0) return null;
        try
        {
            using var stream = File.OpenRead(path);
            var image = new BitmapImage();
            image.BeginInit();
            image.CacheOption = BitmapCacheOption.OnLoad; // do not keep the file open
            image.StreamSource = stream;
            image.EndInit();
            image.Freeze();
            return image;
        }
        catch (Exception) { return null; } // the grid is still usable without the picture
    }

    protected override Size MeasureOverride(Size availableSize) =>
        _picture == null ? new Size(0, 0)
            : new Size(_picture.PixelWidth * _zoom, _picture.PixelHeight * _zoom);

    private Rect OnScreen(Rect box) => new(box.X * _zoom, box.Y * _zoom, box.Width * _zoom, box.Height * _zoom);

    private Brush Theme(string key) => (Brush)FindResource(key);

    protected override void OnRender(DrawingContext dc)
    {
        if (_picture == null) return;
        dc.DrawImage(_picture, new Rect(0, 0, _picture.PixelWidth * _zoom, _picture.PixelHeight * _zoom));
        if (_doc == null) return;

        var grid = new Pen(Theme("SheetLineBrush"), 1);
        foreach (var cell in _doc.Cells)
            if (cell.Box.Width > 0 && Shows(cell)) dc.DrawRectangle(null, grid, OnScreen(cell.Box));

        // state boxes: a white edge on both sides keeps them visible on coloured bands
        var halo = Theme("PictureHaloBrush");
        var pendingHalo = new Pen(halo, 4);
        var pending = new Pen(Theme("PicturePendingBrush"), 2)
        {
            DashStyle = new DashStyle(new double[] { 3, 2 }, 0),
            DashCap = PenLineCap.Flat,
        };
        // a doubtful cell that may be why a total is wrong gets a heavier dashed box
        var suspectHalo = new Pen(halo, 6);
        var suspect = new Pen(Theme("PicturePendingBrush"), 4)
        {
            DashStyle = new DashStyle(new double[] { 2, 1 }, 0),
            DashCap = PenLineCap.Flat,
        };
        var wrong = new Pen(Theme("PictureMismatchBrush"), 2);
        foreach (var cell in _doc.Cells)
        {
            var mismatch = _doc.Mismatch(cell.Row, cell.Col);
            if (!mismatch && !cell.Pending || cell.Box.Width <= 0 || !Shows(cell)) continue;
            var area = OnScreen(cell.Box);
            var heavy = _doc.Suspect(cell.Row, cell.Col);
            dc.DrawRectangle(null, heavy && !mismatch ? suspectHalo : pendingHalo, area);
            dc.DrawRectangle(null, mismatch ? wrong : heavy ? suspect : pending, area);
        }

        var selected = _doc.At(_row, _col);
        if (selected == null || selected.Box.Width <= 0 || !Shows(selected)) return;
        var frame = OnScreen(selected.Box);
        dc.DrawRectangle(null, new Pen(halo, 6), frame);
        dc.DrawRectangle(null, new Pen(Theme("PictureSelectedBrush"), 4), frame);
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonDown(e);
        if (_picture == null || Host == null) return;
        _down = true;
        _dragging = false;
        _pressed = e.GetPosition(Host);
        _scrolled = new Point(Host.HorizontalOffset, Host.VerticalOffset);
        CaptureMouse();
        e.Handled = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (!_down || Host == null) return;
        var moved = e.GetPosition(Host) - _pressed;
        if (!_dragging && Math.Abs(moved.X) < 4 && Math.Abs(moved.Y) < 4) return;
        _dragging = true;
        Cursor = Cursors.SizeAll;
        Host.ScrollToHorizontalOffset(_scrolled.X - moved.X);
        Host.ScrollToVerticalOffset(_scrolled.Y - moved.Y);
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonUp(e);
        if (!_down) return;
        var click = !_dragging;
        ReleaseMouseCapture();
        EndDrag();
        e.Handled = true;
        if (!click || _doc == null) return;
        var at = e.GetPosition(this);
        var point = new Point(at.X / _zoom, at.Y / _zoom);
        var hit = _doc.Cells.Where(c => c.Box.Width > 0 && Shows(c) && c.Box.Contains(point))
            .OrderBy(c => c.Box.Width * c.Box.Height).FirstOrDefault();
        if (hit != null) CellClicked?.Invoke(hit.Row, hit.Col);
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        base.OnLostMouseCapture(e);
        EndDrag();
    }

    private void EndDrag()
    {
        _down = _dragging = false;
        ClearValue(CursorProperty);
    }
}
