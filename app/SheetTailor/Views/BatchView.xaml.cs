using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using Microsoft.Win32;
using SheetTailor.Models;
using SheetTailor.Services;

namespace SheetTailor.Views;

/// <summary>A folder or several files to turn into one workbook (功能 7), and what came of it.
/// The engine does the work; the list here only shows what will be asked for.</summary>
public partial class BatchView : UserControl
{
    private static readonly string[] Types =
        { ".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".tif", ".tiff", ".webp", ".gif", ".pdf" };
    private const int Listed = 500; // names shown before a run; all of them are processed

    private readonly List<string> _files = new();
    private bool _idle = true;
    private int _count; // files that would be processed

    public BatchView()
    {
        InitializeComponent();
        ListSources();
    }

    public event Action? StartRequested;

    private MaskSettings? _mask;
    private bool MaskUnusable => _mask is { Unusable: true };

    /// <summary>Shows the program's 個資遮碼 choice on this page.</summary>
    public void Use(MaskSettings mask)
    {
        _mask = mask;
        Mask.Use(mask);
        mask.Changed += UpdateButtons;
        UpdateButtons();
    }

    /// <summary>The folder chosen, or empty when single files were chosen.</summary>
    public string Folder { get; private set; } = "";
    public IReadOnlyList<string> Files => _files;
    public string Mode => AppendRadio.IsChecked == true ? "append" : "sheets";
    public string Roc => RocBox.IsChecked == true ? "ad" : "keep";

    public bool Idle
    {
        get => _idle;
        set
        {
            _idle = value;
            UpdateButtons();
        }
    }

    /// <summary>Takes dropped or chosen paths: one folder, or any number of files.</summary>
    public void Take(IReadOnlyList<string> paths)
    {
        if (!_idle || paths.Count == 0) return;
        var folder = paths.FirstOrDefault(Directory.Exists);
        if (folder != null)
        {
            Folder = folder;
            _files.Clear();
        }
        else
        {
            var wanted = paths.Where(p => Types.Contains(Path.GetExtension(p).ToLowerInvariant())).ToList();
            if (wanted.Count == 0) return;
            if (Folder.Length > 0) _files.Clear(); // single files replace a folder
            Folder = "";
            _files.AddRange(NaturalOrder.ByName(wanted.Distinct(StringComparer.OrdinalIgnoreCase)
                .Where(p => !_files.Contains(p, StringComparer.OrdinalIgnoreCase)).ToList()));
        }
        ListSources();
    }

    public void ChooseFiles() => OnFiles(this, new RoutedEventArgs());

    private void OnFolder(object sender, RoutedEventArgs e)
    {
        if (!_idle) return;
        var dialog = new OpenFolderDialog { Title = "選擇要批次處理的資料夾" };
        if (dialog.ShowDialog(Window.GetWindow(this)) == true) Take(new[] { dialog.FolderName });
    }

    private void OnFiles(object sender, RoutedEventArgs e)
    {
        if (!_idle) return;
        var pattern = string.Join(";", Types.Select(t => "*" + t));
        var dialog = new OpenFileDialog
        {
            Title = "選擇要批次處理的檔案", Multiselect = true,
            Filter = $"圖片或 PDF|{pattern}|所有檔案|*.*",
        };
        if (dialog.ShowDialog(Window.GetWindow(this)) == true) Take(dialog.FileNames);
    }

    private void OnClear(object sender, RoutedEventArgs e)
    {
        Folder = "";
        _files.Clear();
        ListSources();
    }

    private void OnStart(object sender, RoutedEventArgs e) => StartRequested?.Invoke();

    private List<string> FolderFiles()
    {
        try
        {
            return NaturalOrder.ByName(Directory.EnumerateFiles(Folder)
                    .Where(p => Types.Contains(Path.GetExtension(p).ToLowerInvariant())
                                && !Path.GetFileName(p).StartsWith("~$", StringComparison.Ordinal)
                                && !Path.GetFileName(p).StartsWith(".", StringComparison.Ordinal)))
                .ToList();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException)
        {
            return new List<string>();
        }
    }

    private void UpdateButtons()
    {
        FolderButton.IsEnabled = FilesButton.IsEnabled = _idle;
        ClearButton.IsEnabled = _idle && (Folder.Length > 0 || _files.Count > 0);
        SheetsRadio.IsEnabled = AppendRadio.IsEnabled = RocBox.IsEnabled = _idle;
        Mask.IsEnabled = _idle;
        StartButton.IsEnabled = _idle && _count > 0 && !MaskUnusable;
    }

    // ================================================================ the list
    private void ListSources()
    {
        var names = Folder.Length > 0 ? FolderFiles() : _files.ToList();
        _count = names.Count;
        SourceText.Text = Folder.Length > 0 ? $"資料夾：{Folder}（{names.Count} 個檔案）"
            : names.Count > 0 ? $"已選 {names.Count} 個檔案" : "";
        SourceText.ToolTip = Folder.Length > 0 ? Folder : null;
        Begin(1);
        for (int i = 0; i < Math.Min(names.Count, Listed); i++)
            Put(i, 0, Words(Path.GetFileName(names[i]), tip: names[i]));
        if (names.Count > Listed)
            Put(Listed, 0, Words($"…還有 {names.Count - Listed} 個檔案", muted: true));
        EmptyText.Visibility = names.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        EmptyText.Text = Folder.Length > 0 ? "這個資料夾的最上層沒有圖片或 PDF" : "選一個資料夾或幾個檔案，也可以直接拖進來";
        UpdateButtons();
    }

    /// <summary>The "summary" the engine returned: one line for each file or PDF page.</summary>
    public void ShowResults(JsonArray summary)
    {
        Begin(6);
        var heads = new[] { "檔案", "頁", "表格", "疑慮格", "驗算", "寫入位置／訊息" };
        for (int c = 0; c < heads.Length; c++) Put(0, c, Words(heads[c], muted: true));
        var row = 1;
        foreach (var node in summary.OfType<JsonObject>())
        {
            var error = CellView.Str(node["error"]);
            var doubts = CellView.Number(node["doubts"]);
            var verdict = CellView.Str(node["verify"]);
            var where = string.Join("、", (node["sheets"] as JsonArray)?.Select(CellView.Str) ?? Enumerable.Empty<string>());
            var message = CellView.Str(node["message"]);
            Put(row, 0, Words(CellView.Str(node["file"])));
            Put(row, 1, Words(node["page"] == null ? "" : CellView.Number(node["page"]).ToString()));
            Put(row, 2, Words(error.Length > 0 ? "✗" : CellView.Number(node["tables"]).ToString()));
            // the same two colours as in the table: yellow to be checked, red for a total that is off
            Put(row, 3, doubts > 0 ? Badge(doubts.ToString(), "SheetPendingBrush", "SheetPendingTextBrush")
                : Words(error.Length > 0 ? "" : "0"));
            Put(row, 4, verdict.Contains('✗') ? Badge(verdict, "SheetMismatchBrush", "SheetMismatchTextBrush")
                : Words(verdict));
            Put(row, 5, Words(error.Length > 0 ? "✗ " + error
                : where.Length > 0 && message.Length > 0 ? $"{where}（{message}）" : where + message));
            row++;
        }
        EmptyText.Visibility = Visibility.Collapsed;
        Scroll.ScrollToTop();
        Table.BeginAnimation(OpacityProperty, new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(350)));
    }

    private void Begin(int columns)
    {
        Table.Children.Clear();
        Table.RowDefinitions.Clear();
        Table.ColumnDefinitions.Clear();
        for (int c = 0; c < columns; c++)
            Table.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
    }

    private void Put(int row, int column, FrameworkElement element)
    {
        while (Table.RowDefinitions.Count <= row)
            Table.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        element.Margin = new Thickness(0, 3, 18, 3);
        Grid.SetRow(element, row);
        Grid.SetColumn(element, column);
        Table.Children.Add(element);
    }

    private TextBlock Words(string text, bool muted = false, string? tip = null)
    {
        var block = new TextBlock { Text = text, FontSize = 13, TextWrapping = TextWrapping.Wrap, MaxWidth = 420 };
        if (muted) block.Foreground = (Brush)FindResource("SheetMutedBrush");
        if (tip != null) block.ToolTip = tip;
        return block;
    }

    private Border Badge(string text, string back, string front)
    {
        var words = Words(text);
        words.Foreground = (Brush)FindResource(front);
        return new Border
        {
            Background = (Brush)FindResource(back), CornerRadius = new CornerRadius(4), Padding = new Thickness(6, 0, 6, 0),
            HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top, Child = words,
        };
    }
}
