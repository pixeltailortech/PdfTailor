using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using SheetTailor.Models;

namespace SheetTailor;

/// <summary>What the engine says about a table besides its cells: whether the totals add up,
/// and what chart of it could go into the .xlsx file.</summary>
public partial class MainWindow
{
    private JsonObject? _chartOptions;  // of the table _chartDoc
    private SheetDoc? _chartDoc;
    private int _chartAsk;              // only the newest question is shown
    private bool _filling;              // while the chart controls are being filled

    /// <summary>After a table was read or changed: check its totals and what can be charted.</summary>
    private async Task Judge(SheetDoc doc)
    {
        if (_closing) return;
        var version = doc.Version;
        try
        {
            var args = new JsonObject { ["table"] = doc.Json.DeepClone() };
            var result = await _engine.CallAsync("tableVerify", args);
            if (result is JsonObject checks && doc.Verified(checks, version) && doc == _doc) Redraw();
        }
        catch (EngineException ex)
        {
            if (!_closing) SetStatus("驗算時發生問題：" + ex.Message);
        }
        if (doc != _doc) return;
        await PreviewMask(doc);
        await RefreshChart();
    }

    private void ShowVerdict(bool visible)
    {
        var doc = _doc;
        var text = visible ? doc?.VerifySummary ?? "" : "";
        var wrong = doc is { HasMismatch: true };
        VerifyText.Text = text;
        VerifyBadge.Visibility = Shown(text.Length > 0);
        VerifyBadge.Background = wrong ? (Brush)FindResource("SheetMismatchBrush") : Brushes.Transparent;
        VerifyText.Foreground = (Brush)FindResource(wrong ? "SheetMismatchTextBrush" : "SheetTextBrush");
        VerifyBadge.Cursor = wrong ? Cursors.Hand : null;
        VerifyBadge.ToolTip = wrong ? "按一下跳到不符的合計格" : null;
    }

    private void OnVerifyBadge(object sender, MouseButtonEventArgs e)
    {
        if (_scan != null || _doc?.FirstMismatch() is not { } at) return;
        CommitTyping(true);
        Table.Focus();
        Table.Select(at.Row, at.Col);
    }

    // ================================================================ chart
    private async Task<JsonObject?> AskChart(SheetDoc doc)
    {
        var args = new JsonObject { ["table"] = doc.Json.DeepClone() };
        if (doc.Chart.Label is { } label) args["labelCol"] = label;
        if (doc.Chart.Values is { } values)
            args["valueCols"] = new JsonArray(values.Select(v => (JsonNode?)JsonValue.Create(v)).ToArray());
        return await _engine.CallAsync("tableChartOptions", args) as JsonObject;
    }

    private async Task RefreshChart()
    {
        var doc = _doc;
        var ask = ++_chartAsk;
        if (doc == null || _closing) return;
        try
        {
            var options = await AskChart(doc);
            if (ask != _chartAsk || doc != _doc) return;
            _chartOptions = options;
            _chartDoc = doc;
            FillChart();
        }
        catch (EngineException ex)
        {
            if (!_closing) SetStatus("無法判斷能否作圖：" + ex.Message);
        }
    }

    private static bool Yes(JsonNode? n) => n is JsonValue v && v.TryGetValue(out bool b) && b;

    private static IEnumerable<JsonObject> Entries(JsonNode? n) =>
        (n as JsonArray)?.OfType<JsonObject>() ?? Enumerable.Empty<JsonObject>();

    /// <summary>The chart type that would be written: the chosen one while it is possible.</summary>
    private static string ChartKind(JsonObject options, SheetDoc doc)
    {
        var chosen = doc.Chart.Type;
        return Entries(options["types"]).Any(t => CellView.Str(t["type"]) == chosen && Yes(t["enabled"]))
            ? chosen : CellView.Str(options["defaults"]?["type"]);
    }

    /// <summary>The chart controls, from the engine's last answer.</summary>
    private void FillChart()
    {
        var options = _chartDoc == _doc ? _chartOptions : null;
        var doc = _doc;
        _filling = true;
        try
        {
            ChartLabel.Items.Clear();
            ChartType.Items.Clear();
            ChartValues.Children.Clear();
            if (options != null && doc != null)
            {
                var chosenLabel = CellView.Number(options["defaults"]?["labelCol"], -1);
                foreach (var entry in Entries(options["labels"]))
                {
                    var col = CellView.Number(entry["col"]);
                    var item = new ComboBoxItem { Content = Named(entry), Tag = col };
                    ChartLabel.Items.Add(item);
                    if (col == chosenLabel) ChartLabel.SelectedItem = item;
                }
                var kind = ChartKind(options, doc);
                foreach (var entry in Entries(options["types"]))
                {
                    var name = CellView.Str(entry["name"]);
                    var open = Yes(entry["enabled"]);
                    var item = new ComboBoxItem
                    {
                        Content = open ? name : $"{name}（{CellView.Str(entry["reason"])}）",
                        Tag = CellView.Str(entry["type"]),
                        IsEnabled = open,
                    };
                    ChartType.Items.Add(item);
                    if (CellView.Str(entry["type"]) == kind) ChartType.SelectedItem = item;
                }
                var picked = (options["defaults"]?["valueCols"] as JsonArray)?.Select(v => CellView.Number(v))
                    .ToHashSet() ?? new HashSet<int>();
                foreach (var entry in Entries(options["values"]))
                {
                    var col = CellView.Number(entry["col"]);
                    var box = new CheckBox
                    {
                        Content = Named(entry),
                        Tag = col,
                        IsChecked = picked.Contains(col),
                        Style = (Style)FindResource("SheetCheck"),
                        Margin = new Thickness(0, 3, 14, 3),
                        Focusable = false,
                    };
                    box.Click += OnChartValue;
                    ChartValues.Children.Add(box);
                }
            }
        }
        finally
        {
            _filling = false;
        }
        ShowChart();
    }

    private static string Named(JsonObject entry)
    {
        var lost = CellView.Number(entry["lost"]);
        var name = CellView.Str(entry["name"]);
        return lost > 0 ? $"{name}（遺失 {lost} 格）" : name;
    }

    /// <summary>Which chart controls can be used, and why not when they cannot.</summary>
    private void ShowChart()
    {
        var options = _chartDoc == _doc ? _chartOptions : null;
        var possible = options != null && Yes(options["enabled"]);
        var wanted = ChartBox.IsChecked == true;
        var reason = options == null || possible ? "" : CellView.Str(options["reason"]);
        var ready = _scan == null && _doc != null && !_writing;
        // a box that is already ticked can always be unticked
        ChartBox.IsEnabled = ready && (possible || wanted);
        ChartReason.Text = reason.Length > 0 ? "無法附圖表：" + reason : "";
        ChartReason.Visibility = Shown(reason.Length > 0);
        ChartBox.ToolTip = reason.Length > 0 ? reason
            : "輸出 xlsx 時，把目前這個表格的圖表放在表格下方；在 Excel 改數字，圖表會跟著更新";
        // the choices are needed when a chart is wanted, or when another choice would make one possible
        var choosable = options != null && Yes(options["fixable"]);
        ChartPanel.Visibility = Shown(choosable && (wanted || !possible));
        ChartPanel.IsEnabled = ready;
        var doubts = options == null ? 0 : CellView.Number(options["unconfirmed"]);
        ChartNote.Text = wanted && possible && doubts > 0 ? $"圖表用到的資料有 {doubts} 格辨識有疑慮" : "";
    }

    private void OnChartBox(object sender, RoutedEventArgs e)
    {
        ShowChart();
        FocusTable();
    }

    private async void OnChartLabel(object sender, SelectionChangedEventArgs e)
    {
        if (_filling || _doc == null || ChartLabel.SelectedItem is not ComboBoxItem { Tag: int col }) return;
        _doc.Chart.Label = col;
        await RefreshChart();
    }

    private void OnChartType(object sender, SelectionChangedEventArgs e)
    {
        if (_filling || _doc == null || ChartType.SelectedItem is not ComboBoxItem { Tag: string kind }) return;
        _doc.Chart.Type = kind;
    }

    private async void OnChartValue(object sender, RoutedEventArgs e)
    {
        if (_filling || _doc == null) return;
        _doc.Chart.Values = ChartValues.Children.OfType<CheckBox>().Where(b => b.IsChecked == true)
            .Select(b => (int)b.Tag).ToList();
        await RefreshChart();
    }

    private void OnDropOpened(object? sender, EventArgs e) => PointerOverPopup(true);

    private void OnDropClosed(object? sender, EventArgs e) => PointerOverPopup(false);

    /// <summary>The "chart" argument of tableExport for the table on screen, or why there is none.</summary>
    private async Task<(JsonObject? Chart, string Note)> ChartRequest(SheetDoc doc, int index)
    {
        var options = await AskChart(doc);
        if (options == null || !Yes(options["enabled"]))
            return (null, "圖表沒有附上：" + CellView.Str(options?["reason"]));
        var values = (options["defaults"]?["valueCols"] as JsonArray)?.DeepClone() ?? new JsonArray();
        var chart = new JsonObject
        {
            ["table"] = index,
            ["type"] = ChartKind(options, doc),
            ["labelCol"] = CellView.Number(options["defaults"]?["labelCol"]),
            ["valueCols"] = values,
        };
        return (chart, "圖表放在目前這個表格的下方。");
    }
}
