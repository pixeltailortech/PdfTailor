using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using Shapes = System.Windows.Shapes;

namespace SheetTailor.Controls;

/// <summary>
/// The waiting animation, the table version of the shared <c>ScanDemo</c>: a printed table, a
/// beam sweeping down it, and each cell turning into a box of the editable grid as the beam
/// passes, one of them yellow (to be checked). Static when Windows animations are off;
/// pauses while hidden.
/// </summary>
public sealed class TableScanDemo : Canvas
{
    private const double PageW = 300, PageH = 190, Cycle = 3.4, Sweep = 2.2;
    private const double Left = 28, Top = 28, RowH = 24;
    private static readonly double[] ColumnW = { 56, 92, 52, 64 };
    private static readonly Color Cyan = Color.FromRgb(0x28, 0xD7, 0xFF);
    private static readonly Color Yellow = Color.FromRgb(0xFF, 0xD2, 0x3F);
    private static readonly Color Rule = Color.FromRgb(0x5B, 0x6F, 0x93);
    private static readonly Color Ink = Color.FromRgb(0x3A, 0x40, 0x4C);
    private readonly Storyboard _story = new() { RepeatBehavior = RepeatBehavior.Forever };
    private bool _built;

    public TableScanDemo()
    {
        Width = PageW + 20;
        Height = PageH + 20;
        IsHitTestVisible = false;
        Loaded += (_, _) => Build();
        IsVisibleChanged += (_, e) =>
        {
            if (!_built) return;
            if ((bool)e.NewValue) _story.Resume(this); else _story.Pause(this);
        };
    }

    private void Build()
    {
        if (_built) return;
        _built = true;
        bool animate = SystemParameters.ClientAreaAnimation;

        Add(new Shapes.Rectangle
        {
            Width = PageW, Height = PageH, RadiusX = 10, RadiusY = 10,
            Fill = new SolidColorBrush(Color.FromRgb(0xF4, 0xF3, 0xEE)),
        }, 10, 10);

        // the header band, then for every cell its rules, its "ink" and the box the scan finds
        double width = 0;
        foreach (var w in ColumnW) width += w;
        Add(new Shapes.Rectangle { Width = width, Height = RowH, Fill = new SolidColorBrush(Color.FromRgb(0xD5, 0xDC, 0xE8)) },
            Left, Top);
        const int rows = 6;
        for (int r = 0; r < rows; r++)
        {
            double x = Left, y = Top + r * RowH;
            for (int c = 0; c < ColumnW.Length; c++)
            {
                var w = ColumnW[c];
                Add(new Shapes.Rectangle
                {
                    Width = w + 1, Height = RowH + 1, Stroke = new SolidColorBrush(Rule), StrokeThickness = 1,
                }, x, y);
                // lengths that differ from cell to cell, figures set to the right
                double ink = Math.Round((w - 16) * (0.45 + 0.5 * ((r * 7 + c * 5) % 10) / 10.0));
                var right = r > 0 && c >= 2;
                Add(new Shapes.Rectangle
                {
                    Width = ink, Height = 6, RadiusX = 2, RadiusY = 2, Fill = new SolidColorBrush(Ink),
                }, right ? x + w - 8 - ink : x + 8, y + (RowH - 6) / 2);

                var colour = r == 3 && c == 2 ? Yellow : Cyan; // one reading to look at again
                var box = new Shapes.Rectangle
                {
                    Width = w - 5, Height = RowH - 5, RadiusX = 3, RadiusY = 3,
                    Stroke = new SolidColorBrush(colour), StrokeThickness = 1.5,
                    Fill = new SolidColorBrush(Color.FromArgb(60, colour.R, colour.G, colour.B)),
                    Opacity = animate ? 0 : 1,
                };
                Add(box, x + 3, y + 3);
                x += w;
                if (!animate) continue;

                // when the beam reaches this cell; the cells of a row light up from the left
                double pass = Sweep * (y + RowH / 2 - 10) / PageH + c * 0.05;
                var show = new DoubleAnimationUsingKeyFrames();
                show.KeyFrames.Add(new DiscreteDoubleKeyFrame(0, At(0)));
                show.KeyFrames.Add(new DiscreteDoubleKeyFrame(0, At(pass)));
                show.KeyFrames.Add(new LinearDoubleKeyFrame(1, At(pass + 0.15)));
                show.KeyFrames.Add(new LinearDoubleKeyFrame(1, At(Cycle - 0.35)));
                show.KeyFrames.Add(new LinearDoubleKeyFrame(0, At(Cycle)));
                Animate(show, box, OpacityProperty);
            }
        }
        if (!animate) return;

        var beam = new Shapes.Rectangle
        {
            Width = PageW, Height = 22,
            Fill = new LinearGradientBrush(
                new GradientStopCollection
                {
                    new GradientStop(Color.FromArgb(0, Cyan.R, Cyan.G, Cyan.B), 0),
                    new GradientStop(Color.FromArgb(70, Cyan.R, Cyan.G, Cyan.B), 0.85),
                    new GradientStop(Color.FromArgb(230, Cyan.R, Cyan.G, Cyan.B), 1),
                },
                new Point(0, 0), new Point(0, 1)),
            Opacity = 0,
        };
        Add(beam, 10, 0);
        Animate(new DoubleAnimation(10 - 22, 10 + PageH - 22, TimeSpan.FromSeconds(Sweep))
            { EasingFunction = new SineEase { EasingMode = EasingMode.EaseInOut } }, beam, TopProperty);
        var glow = new DoubleAnimationUsingKeyFrames();
        glow.KeyFrames.Add(new LinearDoubleKeyFrame(1, At(0.15)));
        glow.KeyFrames.Add(new LinearDoubleKeyFrame(1, At(Sweep - 0.2)));
        glow.KeyFrames.Add(new LinearDoubleKeyFrame(0, At(Sweep)));
        Animate(glow, beam, OpacityProperty);

        _story.Duration = new Duration(TimeSpan.FromSeconds(Cycle));
        _story.Begin(this, true);
        if (!IsVisible) _story.Pause(this);
    }

    private void Add(UIElement element, double x, double y)
    {
        SetLeft(element, x);
        SetTop(element, y);
        Children.Add(element);
    }

    private void Animate(Timeline animation, DependencyObject target, DependencyProperty property)
    {
        Storyboard.SetTarget(animation, target);
        Storyboard.SetTargetProperty(animation, new PropertyPath(property));
        _story.Children.Add(animation);
    }

    private static KeyTime At(double seconds) => KeyTime.FromTimeSpan(TimeSpan.FromSeconds(seconds));
}
