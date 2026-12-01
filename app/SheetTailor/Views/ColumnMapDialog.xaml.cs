using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using SheetTailor.Models;

namespace SheetTailor.Views;

/// <summary>
/// Columns that do not line up (功能 6): the user says where each one goes. Nothing is guessed;
/// the engine fills in only columns whose names are written exactly alike.
/// </summary>
public partial class ColumnMapDialog : Window
{
    private readonly List<ComboBox> _boxes = new();
    private readonly int _targets; // columns of the combined table so far

    /// <param name="conflict">One entry of the "conflicts" of the engine command tableMerge.</param>
    public ColumnMapDialog(JsonObject conflict)
    {
        InitializeComponent();
        HeadingText.Text = $"「{CellView.Str(conflict["label"])}」{CellView.Str(conflict["reason"])}";
        var columns = (conflict["columns"] as JsonArray)?.OfType<JsonObject>().ToList() ?? new List<JsonObject>();
        var total = (conflict["base"] as JsonArray)?.OfType<JsonObject>().ToList() ?? new List<JsonObject>();
        var suggest = conflict["suggest"] as JsonArray;
        _targets = total.Count;
        var muted = (Brush)FindResource("SheetMutedBrush");

        for (int i = 0; i < columns.Count; i++)
        {
            var grid = new Grid { Margin = new Thickness(0, 6, 0, 6) };
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(40) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1.1, GridUnitType.Star) });

            var words = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
            words.Children.Add(new TextBlock
            {
                Text = $"第 {i + 1} 欄：{CellView.Str(columns[i]["title"])}", FontSize = 14,
                TextWrapping = TextWrapping.Wrap,
            });
            var sample = CellView.Str(columns[i]["sample"]);
            if (sample.Length > 0)
                words.Children.Add(new TextBlock
                {
                    Text = "例如：" + sample, FontSize = 12, Foreground = muted,
                    TextTrimming = TextTrimming.CharacterEllipsis,
                });
            grid.Children.Add(words);

            var arrow = new TextBlock
            {
                Text = "→", Foreground = muted, HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center,
            };
            Grid.SetColumn(arrow, 1);
            grid.Children.Add(arrow);

            // entries: not chosen, one for each column of the combined table, a new column, leave out
            var box = new ComboBox { Style = (Style)FindResource("SheetCombo"), VerticalAlignment = VerticalAlignment.Center };
            box.Items.Add("（請選擇）");
            for (int c = 0; c < total.Count; c++)
            {
                var example = CellView.Str(total[c]["sample"]);
                box.Items.Add($"總表第 {c + 1} 欄：{CellView.Str(total[c]["title"])}"
                              + (example.Length > 0 ? $"（例如 {example}）" : ""));
            }
            box.Items.Add("＋ 在總表新增這一欄");
            box.Items.Add("✕ 不匯入這一欄");
            var start = suggest != null && i < suggest.Count ? CellView.Number(suggest[i], -1) : -1;
            box.SelectedIndex = start >= 0 && start < total.Count ? start + 1 : 0;
            box.SelectionChanged += (_, _) => Check();
            Grid.SetColumn(box, 2);
            grid.Children.Add(box);
            _boxes.Add(box);
            Rows.Children.Add(grid);
        }
        Check();
    }

    /// <summary>The answer in the engine's form: for each column a number, "new", or null to leave it out.</summary>
    public JsonArray Map()
    {
        var map = new JsonArray();
        foreach (var box in _boxes)
        {
            var i = box.SelectedIndex;
            JsonNode? target = i >= 1 && i <= _targets ? JsonValue.Create(i - 1)
                : i == _targets + 1 ? JsonValue.Create("new") : null;
            map.Add(target);
        }
        return map;
    }

    private void Check()
    {
        var chosen = _boxes.Select(b => b.SelectedIndex).ToList();
        var open = chosen.Count(i => i <= 0);
        var twice = chosen.Where(i => i >= 1 && i <= _targets).GroupBy(i => i).FirstOrDefault(g => g.Count() > 1);
        var skipped = chosen.Count(i => i == _targets + 2);
        WarningText.Text = open > 0 ? $"還有 {open} 欄沒有選。"
            : twice != null ? $"有兩個欄位都對到總表第 {twice.Key} 欄，請改掉其中一個。"
            : skipped == chosen.Count ? "至少要匯入一欄。"
            : skipped > 0 ? $"有 {skipped} 欄不會匯入。" : "";
        ApplyButton.IsEnabled = open == 0 && twice == null && skipped < chosen.Count;
    }

    private void OnApply(object sender, RoutedEventArgs e) => DialogResult = true;
}
