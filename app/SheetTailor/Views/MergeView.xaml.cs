using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using SheetTailor.Models;

namespace SheetTailor.Views;

/// <summary>The pieces waiting to be merged: their order, which table of each, and how to merge.</summary>
public partial class MergeView : UserControl
{
    private readonly List<MergePiece> _pieces = new();
    private readonly Dictionary<string, BitmapSource?> _thumbs = new();
    private bool _idle = true;

    public MergeView()
    {
        InitializeComponent();
        Rebuild();
    }

    public event Action? PasteRequested;
    public event Action? AddRequested;
    public event Action? MergeRequested;
    /// <summary>A drop-down list opened (true) or closed: the window changes the pointer.</summary>
    public event Action<bool>? PopupChanged;

    public IReadOnlyList<MergePiece> Pieces => _pieces;
    public bool DropHeader => HeaderBox.IsChecked == true;
    public bool KeepSubtotal => SubtotalBox.IsChecked == true;

    /// <summary>Nothing can be changed while pictures are read or tables merged.</summary>
    public bool Idle
    {
        get => _idle;
        set
        {
            if (_idle == value) return;
            _idle = value;
            Rebuild();
        }
    }

    public void Add(MergePiece piece)
    {
        _pieces.Add(piece);
        Rebuild();
        if (PieceList.Children[PieceList.Children.Count - 1] is FrameworkElement row)
        {
            row.BeginAnimation(OpacityProperty, new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(320)));
            row.BringIntoView();
        }
    }

    private void OnPaste(object sender, RoutedEventArgs e) => PasteRequested?.Invoke();

    private void OnAdd(object sender, RoutedEventArgs e) => AddRequested?.Invoke();

    private void OnMerge(object sender, RoutedEventArgs e) => MergeRequested?.Invoke();

    private void OnClear(object sender, RoutedEventArgs e)
    {
        _pieces.Clear();
        _thumbs.Clear();
        Rebuild();
    }

    private void Move(int from, int to)
    {
        if (to < 0 || to >= _pieces.Count) return;
        var piece = _pieces[from];
        _pieces.RemoveAt(from);
        _pieces.Insert(to, piece);
        Rebuild();
    }

    private void Remove(int index)
    {
        _pieces.RemoveAt(index);
        Rebuild();
    }

    private void Rebuild()
    {
        PieceList.Children.Clear();
        for (int i = 0; i < _pieces.Count; i++) PieceList.Children.Add(Row(i));
        EmptyText.Visibility = _pieces.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        PasteButton.IsEnabled = AddButton.IsEnabled = _idle;
        ClearButton.IsEnabled = _idle && _pieces.Count > 0;
        HeaderBox.IsEnabled = SubtotalBox.IsEnabled = _idle;
        MergeButton.IsEnabled = _idle && _pieces.Count > 1;
        HintText.Text = _pieces.Count switch
        {
            0 => "",
            1 => "再加入至少一段，才能合併。",
            _ => $"依畫面上的順序合併 {_pieces.Count} 段。",
        };
    }

    private FrameworkElement Row(int i)
    {
        var piece = _pieces[i];
        var muted = (Brush)FindResource("SheetMutedBrush");
        var grid = new Grid();
        foreach (var width in new[] { new GridLength(34), new GridLength(132), new GridLength(1, GridUnitType.Star), GridLength.Auto })
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = width });

        var number = new TextBlock
        {
            Text = (i + 1).ToString(), FontSize = 18, FontWeight = FontWeights.SemiBold,
            VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Center,
        };
        grid.Children.Add(number);

        var picture = new Border
        {
            Background = Brushes.White, Width = 120, Height = 72, VerticalAlignment = VerticalAlignment.Center,
            Child = new Image { Source = Thumbnail(piece.Table.ImagePath), Stretch = Stretch.Uniform },
        };
        Grid.SetColumn(picture, 1);
        grid.Children.Add(picture);

        var words = new StackPanel { Margin = new Thickness(10, 0, 10, 0), VerticalAlignment = VerticalAlignment.Center };
        words.Children.Add(new TextBlock
        {
            Text = piece.Label(i + 1), FontSize = 14, FontWeight = FontWeights.SemiBold,
            TextTrimming = TextTrimming.CharacterEllipsis, ToolTip = piece.Label(i + 1),
        });
        var doc = piece.Table;
        var doubts = doc.PendingCount;
        words.Children.Add(new TextBlock
        {
            Text = $"{doc.Rows} 列 × {doc.Cols} 欄" + (doubts > 0 ? $"　辨識有疑慮 {doubts} 格" : ""),
            FontSize = 12, Margin = new Thickness(0, 4, 0, 0),
            Foreground = doubts > 0 ? (Brush)FindResource("SheetPendingBrush") : muted,
        });
        if (piece.Tables.Count > 1)
        {
            var box = new ComboBox
            {
                Style = (Style)FindResource("SheetCombo"), HorizontalAlignment = HorizontalAlignment.Left,
                MinWidth = 220, Margin = new Thickness(0, 6, 0, 0), IsEnabled = _idle,
                ToolTip = "這一段找到好幾個表格，選要合併的那一個",
            };
            for (int t = 0; t < piece.Tables.Count; t++)
                box.Items.Add($"表格 {t + 1}（{piece.Tables[t].Rows} 列 × {piece.Tables[t].Cols} 欄）");
            box.SelectedIndex = piece.Chosen;
            box.DropDownOpened += (_, _) => PopupChanged?.Invoke(true);
            box.DropDownClosed += (_, _) => PopupChanged?.Invoke(false);
            box.SelectionChanged += (_, _) =>
            {
                if (box.SelectedIndex < 0 || box.SelectedIndex == piece.Chosen) return;
                piece.Chosen = box.SelectedIndex;
                Dispatcher.BeginInvoke(new Action(Rebuild)); // after the list has closed
            };
            words.Children.Add(box);
        }
        Grid.SetColumn(words, 2);
        grid.Children.Add(words);

        var buttons = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var at = i;
        buttons.Children.Add(Tool("↑", "往前移", _idle && i > 0, () => Move(at, at - 1)));
        buttons.Children.Add(Tool("↓", "往後移", _idle && i < _pieces.Count - 1, () => Move(at, at + 1)));
        buttons.Children.Add(Tool("移除", "從清單拿掉這一段", _idle, () => Remove(at)));
        Grid.SetColumn(buttons, 3);
        grid.Children.Add(buttons);

        return new Border
        {
            BorderBrush = (Brush)FindResource("SheetLineBrush"), BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(8), Padding = new Thickness(8), Margin = new Thickness(0, 0, 0, 8),
            Child = grid,
        };
    }

    private Button Tool(string text, string tip, bool enabled, Action run)
    {
        var button = new Button
        {
            Content = text, ToolTip = tip, IsEnabled = enabled, Focusable = false,
            Style = (Style)FindResource("SheetToolButton"), Margin = new Thickness(6, 0, 0, 0),
        };
        button.Click += (_, _) => run();
        return button;
    }

    /// <summary>A small copy of the picture, kept so that reordering does not read it again.</summary>
    private BitmapSource? Thumbnail(string path)
    {
        if (_thumbs.TryGetValue(path, out var found)) return found;
        BitmapSource? picture = null;
        try
        {
            using var stream = File.OpenRead(path);
            var image = new BitmapImage();
            image.BeginInit();
            image.CacheOption = BitmapCacheOption.OnLoad; // do not keep the file open
            image.DecodePixelWidth = 240;
            image.StreamSource = stream;
            image.EndInit();
            image.Freeze();
            picture = image;
        }
        catch (Exception) { } // the row is still usable without the picture
        return _thumbs[path] = picture;
    }
}
