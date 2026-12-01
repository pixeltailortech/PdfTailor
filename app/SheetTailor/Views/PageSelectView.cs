using System;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace SheetTailor.Views;

/// <summary>
/// One PDF page, fitted into the space there is, on which a rectangle is dragged around the
/// table. The rectangle is kept in page points, as the engine takes it.
/// </summary>
public sealed class PageSelectView : FrameworkElement
{
    private const double Edge = 12, Smallest = 8;
    private static readonly Brush Tint = Frozen(Color.FromArgb(30, 0x03, 0x69, 0xA1));
    private BitmapSource? _picture;
    private Size _page;
    private Point _start;
    private bool _drawing;

    public PageSelectView()
    {
        Cursor = Cursors.Cross;
        RenderOptions.SetBitmapScalingMode(this, BitmapScalingMode.HighQuality);
    }

    /// <summary>The dragged rectangle in page points; null means the whole page.</summary>
    public Rect? Region { get; private set; }

    public event Action? RegionChanged;

    /// <summary>Another page: its size in points and the rectangle it had before.</summary>
    public void Show(Size page, Rect? region)
    {
        EndDrag();
        _picture = null;
        _page = page;
        Region = region;
        InvalidateVisual();
        RegionChanged?.Invoke();
    }

    public void SetPicture(BitmapSource? picture)
    {
        _picture = picture;
        InvalidateVisual();
    }

    public void ClearRegion()
    {
        EndDrag();
        Region = null;
        InvalidateVisual();
        RegionChanged?.Invoke();
    }

    protected override Size MeasureOverride(Size availableSize) =>
        new(double.IsInfinity(availableSize.Width) ? 0 : availableSize.Width,
            double.IsInfinity(availableSize.Height) ? 0 : availableSize.Height);

    /// <summary>Where the page lies on screen, and screen units per point (0 when it cannot be shown).</summary>
    private (Rect Sheet, double Scale) Fit()
    {
        double width = ActualWidth - 2 * Edge, height = ActualHeight - 2 * Edge;
        if (_page.Width <= 0 || _page.Height <= 0 || width <= 0 || height <= 0) return (Rect.Empty, 0);
        var k = Math.Min(width / _page.Width, height / _page.Height);
        return (new Rect((ActualWidth - _page.Width * k) / 2, Edge, _page.Width * k, _page.Height * k), k);
    }

    protected override void OnRender(DrawingContext dc)
    {
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(0, 0, ActualWidth, ActualHeight)); // takes the mouse
        var (sheet, k) = Fit();
        if (k <= 0) return;
        dc.DrawRectangle(Brushes.White, new Pen((Brush)FindResource("SheetLineBrush"), 1), sheet);
        if (_picture != null) dc.DrawImage(_picture, sheet);
        else
        {
            var wait = new FormattedText("載入頁面…", System.Globalization.CultureInfo.CurrentUICulture,
                FlowDirection.LeftToRight, new Typeface("Microsoft JhengHei UI"), 14, Brushes.Gray,
                VisualTreeHelper.GetDpi(this).PixelsPerDip);
            dc.DrawText(wait, new Point(sheet.X + (sheet.Width - wait.Width) / 2, sheet.Y + sheet.Height / 3));
        }
        if (Region is not { } r) return;
        var area = new Rect(sheet.X + r.X * k, sheet.Y + r.Y * k, r.Width * k, r.Height * k);
        dc.DrawRectangle(Tint, new Pen((Brush)FindResource("PictureHaloBrush"), 5), area);
        dc.DrawRectangle(null, new Pen((Brush)FindResource("PictureSelectedBrush"), 3), area);
    }

    /// <summary>The mouse on the page, in points, kept inside it.</summary>
    private Point OnPage(MouseEventArgs e)
    {
        var (sheet, k) = Fit();
        var at = e.GetPosition(this);
        return new Point(Math.Clamp((at.X - sheet.X) / k, 0, _page.Width),
            Math.Clamp((at.Y - sheet.Y) / k, 0, _page.Height));
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonDown(e);
        if (Fit().Scale <= 0) return;
        _start = OnPage(e);
        _drawing = CaptureMouse();
        Region = null;
        InvalidateVisual();
        RegionChanged?.Invoke();
        e.Handled = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (!_drawing || Fit().Scale <= 0) return;
        Region = new Rect(_start, OnPage(e));
        InvalidateVisual();
        RegionChanged?.Invoke();
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonUp(e);
        if (!_drawing) return;
        EndDrag();
        e.Handled = true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        base.OnLostMouseCapture(e);
        EndDrag();
    }

    private void EndDrag()
    {
        if (!_drawing) return;
        _drawing = false;
        ReleaseMouseCapture();
        var k = Fit().Scale;
        // a click, or a slip of the hand, is not a rectangle
        if (Region is { } r && (r.Width * k < Smallest || r.Height * k < Smallest))
        {
            Region = null;
            InvalidateVisual();
        }
        RegionChanged?.Invoke();
    }

    private static Brush Frozen(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }
}
