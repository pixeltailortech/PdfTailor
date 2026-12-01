using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using SheetTailor.Models;
using SheetTailor.Views;

namespace SheetTailor;

/// <summary>The table on screen: choosing it, checking and editing its cells, changing its shape.</summary>
public partial class MainWindow
{
    // ================================================================ the table on screen
    private void Choose(SheetDoc doc)
    {
        CommitTyping();
        _doc = doc;
        Switch(View.Work);
        TitleText.Text = doc.Title;
        TitleText.Visibility = doc.Title.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        NotesText.Text = doc.Notes;
        NotesText.Visibility = doc.Notes.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        Picture.Show(doc);
        Table.Show(doc);
        GridScroll.ScrollToHorizontalOffset(0);
        GridScroll.ScrollToVerticalOffset(0);
        BuildPicker();
        Table.Select(0, 0);
        UpdateState();
        FillChart(); // empty until the engine answers for this table
        _ = Judge(doc);
        FocusTable();
    }

    /// <summary>One button for each table found, when there are several.</summary>
    private void BuildPicker()
    {
        TablePicker.Children.Clear();
        if (_docs.Count < 2) return;
        for (int i = 0; i < _docs.Count; i++)
        {
            var doc = _docs[i];
            var button = new Button
            {
                Content = $"表格 {i + 1}（{doc.Rows} 列 × {doc.Cols} 欄）",
                Style = (Style)FindResource("SheetGhostButton"),
                Focusable = false,
                Margin = new Thickness(0, 0, 8, 0),
            };
            if (doc == _doc)
            {
                button.BorderBrush = (Brush)FindResource("SheetAccentBrush");
                button.BorderThickness = new Thickness(2);
            }
            button.Click += (_, _) => Choose(doc);
            TablePicker.Children.Add(button);
        }
    }

    private void FocusTable() =>
        Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() =>
        {
            if (_doc != null && Work.IsVisible) Table.Focus();
        }));

    private void OnRaw(object sender, RoutedEventArgs e)
    {
        var on = RawBox.IsChecked == true;
        CommitTyping(true);
        Table.ShowRaw = on;
        RawBox.IsChecked = Table.ShowRaw;
        FocusTable();
    }

    private void OnSelection()
    {
        Picture.Select(Table.SelectedRow, Table.SelectedCol);
        UpdateState();
    }

    private void Redraw()
    {
        Table.Refresh();
        Picture.Select(Table.SelectedRow, Table.SelectedCol);
        UpdateState();
    }

    /// <summary>What is on screen, the cell line, the count of doubtful cells and which buttons work.</summary>
    private void UpdateState()
    {
        var idle = _scan == null;
        var convert = NavConvert.Tag as string == "active";
        var work = _view == View.Work;
        var cell = _doc?.At(Table.SelectedRow, Table.SelectedCol);
        var pending = _doc?.PendingCount ?? 0;
        CellText.Text = _doc == null ? "" : Describe(Table.SelectedRow, Table.SelectedCol, cell,
            _doc.Role(Table.SelectedRow), cell == null ? null : _doc.CheckAt(cell.Row, cell.Col),
            cell == null ? null : _doc.MaskedAt(cell.Row, cell.Col));
        FillBox();
        PendingText.Text = _doc != null && convert && work ? $"辨識有疑慮 {pending} 格" : "";
        PendingText.Foreground = (Brush)FindResource(pending > 0 ? "SheetPendingBrush" : "SheetMutedBrush");
        ShowVerdict(convert && work);

        PdfBackButton.Visibility = Shown(_view != View.Pick && PdfPick.HasFile);
        TableBackButton.Visibility = Shown(_view == View.Pick && _doc != null);
        TablePicker.Visibility = Shown(work);
        OutputBar.Visibility = Shown(convert && work);
        SourceBox.Visibility = Shown(_docs.Any(d => d.Paged));
        MergePage.Idle = idle && !_merging;
        BatchPage.Idle = idle;
        PasteButton.IsEnabled = OpenButton.IsEnabled = PdfBackButton.IsEnabled = TableBackButton.IsEnabled =
            TablePicker.IsEnabled = idle && !_opening;

        var output = idle && _doc != null && !_writing;
        // masking switched on with nothing to look for: nothing leaves until that is settled
        CopyButton.IsEnabled = XlsxButton.IsEnabled = CsvButton.IsEnabled = output && !_mask.Unusable;
        OutputMask.IsEnabled = idle && !_writing;
        ShowMaskSummary();
        RocBox.IsEnabled = output && !_changing;
        SourceBox.IsEnabled = output;
        NextButton.IsEnabled = idle && pending > 0;
        var change = idle && _doc != null && !_changing;
        SplitRowButton.IsEnabled = AddRowButton.IsEnabled = AddColumnButton.IsEnabled = MoreButton.IsEnabled = change;
        DeleteRowButton.IsEnabled = change && _doc!.Rows > 1;
        DeleteColumnButton.IsEnabled = change && _doc!.Cols > 1;
        ShowChart();
    }

    private static Visibility Shown(bool yes) => yes ? Visibility.Visible : Visibility.Collapsed;

    private static string Describe(int row, int col, CellView? cell, string role, TotalCheck? check, string? masked)
    {
        var parts = new List<string> { $"第 {row + 1} 列・第 {col + 1} 欄" };
        var kind = role switch
        {
            "header" => "表頭列", "total" => "合計列", "subtotal" => "小計列", "ignore" => "忽略的列（不輸出）", _ => "",
        };
        if (kind.Length > 0) parts.Add(kind);
        if (cell is { Lost: true })
            parts.Add("原圖資料遺失，請在 Excel 拉寬欄位後重新截圖");
        else if (cell != null)
        {
            if (cell.Raw.Length > 0 && cell.Raw != cell.Text) parts.Add("原文：" + cell.Raw.Replace('\n', ' '));
            if (cell.Ambiguous) parts.Add("日期的月／日順序無法判斷");
            if (cell.Low) parts.Add("辨識有疑慮：信心偏低或格式異常，請對照原圖");
            if (cell.Edited && !cell.Pending) parts.Add("已修改");
        }
        if (check != null) parts.Add(check.Ok == true ? "驗算相符" : check.Message);
        if (masked != null) parts.Add("輸出時遮碼：" + masked);
        return string.Join("　｜　", parts);
    }

    // ================================================================ checking and editing
    private async void OnEdited(SheetDoc doc, int row, int col, string text)
    {
        doc.Edit(row, col, text);
        _uncopied.Add(doc);
        Redraw();
        await Normalise(doc);
    }

    /// <summary>The engine formats numbers and dates and judges again which cells are doubtful.
    /// False when it could not.</summary>
    private async Task<bool> Normalise(SheetDoc doc)
    {
        if (_closing) return false;
        var version = doc.Version;
        try
        {
            var args = new JsonObject { ["table"] = doc.Json.DeepClone(), ["rocDate"] = Roc };
            var result = await _engine.CallAsync("tableNormalize", args);
            // a newer change makes this answer old; that change asks again
            if (result?["table"] is JsonObject table && doc.Accept(table, version))
            {
                if (doc == _doc) Redraw();
                _ = Judge(doc);
            }
            return true;
        }
        catch (EngineException ex)
        {
            if (!_closing) SetStatus("整理數字時發生問題：" + ex.Message);
            return false;
        }
    }

    private void OnNext(object sender, RoutedEventArgs e) => NextPending();

    private void NextPending()
    {
        var doc = _doc;
        if (doc == null || _scan != null) return;
        CommitTyping(true);
        var here = Table.SelectedRow * doc.Cols + Table.SelectedCol;
        var waiting = doc.Cells.Where(c => c.Pending).ToList(); // in reading order
        var next = waiting.FirstOrDefault(c => c.Row * doc.Cols + c.Col > here) ?? waiting.FirstOrDefault();
        if (next != null)
        {
            Table.Focus();
            Table.Select(next.Row, next.Col);
            return;
        }
        var others = _docs.Select((d, i) => (Doc: d, Number: i + 1))
            .Where(x => x.Doc != doc && x.Doc.PendingCount > 0)
            .Select(x => $"表格 {x.Number} 有 {x.Doc.PendingCount} 格")
            .ToList();
        SetStatus("這個表格沒有辨識有疑慮的格子。" + (others.Count > 0 ? string.Join("，", others) + "。" : ""));
    }

    private async Task UndoRedo(bool redo)
    {
        var doc = _doc;
        if (doc == null || !(redo ? doc.Redo() : doc.Undo())) return;
        _uncopied.Add(doc);
        Redraw();
        await Normalise(doc);
    }

    // ================================================================ the edit box
    /// <summary>Takes what was typed, in the cell or in the edit box.</summary>
    private void CommitTyping(bool refocus = false)
    {
        Table.CommitEdit(refocus);
        CommitBox();
    }

    private void CommitBox()
    {
        var doc = _boxDoc;
        var text = SheetGridView.Lines(CellBox.Text);
        if (doc == null || text == _boxStart) return;
        _boxStart = CellBox.Text = text;
        OnEdited(doc, _boxRow, _boxCol, text);
    }

    /// <summary>Shows the selected cell in the edit box, without disturbing what is being typed there.</summary>
    private void FillBox()
    {
        int row = Table.SelectedRow, col = Table.SelectedCol;
        var same = _boxDoc == _doc && _boxRow == row && _boxCol == col;
        if (same && CellBox.Text != _boxStart) return;
        if (!same) CommitBox(); // leaving a place with something typed for it
        _boxDoc = _doc;
        _boxRow = row;
        _boxCol = col;
        _boxStart = SheetGridView.Lines(_doc?.At(row, col)?.Text ?? "");
        if (CellBox.Text != _boxStart) CellBox.Text = _boxStart;
        CellBox.IsEnabled = _doc != null && _scan == null;
    }

    private void OnCellBoxKey(object sender, KeyEventArgs e)
    {
        var shift = (Keyboard.Modifiers & ModifierKeys.Shift) != 0;
        if ((Keyboard.Modifiers & ModifierKeys.Control) != 0) return; // copy, paste and undo are the box's own
        if (e.Key == Key.System && e.SystemKey == Key.Enter) SheetGridView.InsertBreak(CellBox);
        else if (e.Key is Key.Enter or Key.Tab)
        {
            CommitBox();
            Table.Focus();
            if (e.Key == Key.Enter) Table.Move(shift ? -1 : 1, 0);
            else Table.Move(0, shift ? -1 : 1);
        }
        else if (e.Key == Key.Escape)
        {
            CellBox.Text = _boxStart;
            Table.Focus();
        }
        else return;
        e.Handled = true;
    }

    private void OnCellBoxLeft(object sender, KeyboardFocusChangedEventArgs e)
    {
        // the box's own copy / paste menu
        if (e.NewFocus is System.Windows.Controls.ContextMenu or System.Windows.Controls.MenuItem) return;
        CommitBox();
    }

    // ================================================================ rows, columns, merged cells
    private async void OnSplitRow(object sender, RoutedEventArgs e) => await ChangeTable("splitRow");

    private async void OnAddRow(object sender, RoutedEventArgs e) => await ChangeTable("insertRow", below: true);

    private async void OnDeleteRow(object sender, RoutedEventArgs e) => await ChangeTable("deleteRow");

    private async void OnAddColumn(object sender, RoutedEventArgs e) => await ChangeTable("insertColumn", below: true);

    private async void OnDeleteColumn(object sender, RoutedEventArgs e) => await ChangeTable("deleteColumn");

    private void OnMore(object sender, RoutedEventArgs e)
    {
        if (_doc == null) return;
        CommitTyping(true);
        var menu = new System.Windows.Controls.ContextMenu
        {
            Style = (Style)FindResource("SheetMenu"),
            PlacementTarget = MoreButton,
            Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom,
        };
        FillMenu(menu);
        menu.IsOpen = true;
    }

    /// <summary>Everything that can be done to the shape of the table, for the selected cell.</summary>
    private void FillMenu(System.Windows.Controls.ContextMenu menu)
    {
        menu.Items.Clear();
        var doc = _doc;
        if (doc == null) return;
        var cell = doc.At(Table.SelectedRow, Table.SelectedCol);
        int rows = cell?.RowSpan ?? 1, cols = cell?.ColSpan ?? 1;

        void Add(string text, Func<Task> run, bool enabled = true)
        {
            var item = new MenuItem { Header = text, IsEnabled = enabled, Style = (Style)FindResource("SheetMenuItem") };
            item.Click += async (_, _) => await run();
            menu.Items.Add(item);
        }
        void Line() => menu.Items.Add(new Separator { Style = (Style)FindResource("SheetMenuLine") });

        Add("在上方插入一列", () => ChangeTable("insertRow"));
        Add("在下方插入一列", () => ChangeTable("insertRow", below: true));
        Add("拆成兩列（依換行分配文字）", () => ChangeTable("splitRow"));
        Add("與下一列併成一列", () => ChangeTable("mergeRows"), Table.SelectedRow + 1 < doc.Rows);
        Add("刪除這一列", () => ChangeTable("deleteRow"), doc.Rows > 1);
        Line();
        Add("在左邊插入一欄", () => ChangeTable("insertColumn"));
        Add("在右邊插入一欄", () => ChangeTable("insertColumn", below: true));
        Add("刪除這一欄", () => ChangeTable("deleteColumn"), doc.Cols > 1);
        Line();
        Add("與右邊的格子合併", () => ChangeTable("merge", wider: 1), Table.SelectedCol + cols < doc.Cols);
        Add("與下面的格子合併", () => ChangeTable("merge", taller: 1), Table.SelectedRow + rows < doc.Rows);
        Add("取消合併", () => ChangeTable("unmerge"), rows > 1 || cols > 1);
        Line();
        var now = doc.Role(Table.SelectedRow);
        foreach (var (role, name) in new[]
                 { ("header", "表頭"), ("data", "一般資料"), ("total", "合計"), ("subtotal", "小計"), ("ignore", "忽略（不輸出）") })
            Add($"{(role == now ? "●" : "○")} 這一列是：{name}", () => ChangeTable("setRole", role: role), role != now);
    }

    /// <summary>
    /// Asks the engine to change the shape of the table at the selected cell. <paramref name="below"/>
    /// puts an inserted row under it (a column: to its right); <paramref name="wider"/> and
    /// <paramref name="taller"/> are how far a merge reaches beyond it.
    /// </summary>
    private async Task ChangeTable(string op, bool below = false, int wider = 0, int taller = 0, string role = "")
    {
        var doc = _doc;
        if (doc == null || _scan != null || _changing) return;
        CommitTyping(true);
        _changing = true;
        UpdateState();
        int row = Table.SelectedRow, col = Table.SelectedCol;
        var cell = doc.At(row, col);
        int rows = cell?.RowSpan ?? 1, cols = cell?.ColSpan ?? 1;
        if (below && op == "insertRow") row += rows;
        if (below && op == "insertColumn") col += cols;
        try
        {
            await Normalise(doc); // anything just typed is settled before the version is noted
            var version = doc.Version;
            var args = new JsonObject
            {
                ["table"] = doc.Json.DeepClone(), ["op"] = op, ["r"] = row, ["c"] = col,
                ["rs"] = rows + taller, ["cs"] = cols + wider, ["role"] = role, ["rocDate"] = Roc,
            };
            var result = await _engine.CallAsync("tableEdit", args);
            if (result?["table"] is not JsonObject table || !doc.Replace(table, version))
            {
                SetStatus("表格剛剛有其他修改，請再做一次。");
                return;
            }
            _uncopied.Add(doc);
            _ = Judge(doc);
            if (doc != _doc) return;
            Redraw();
            Table.Select(row, col);
            SetStatus(op == "splitRow"
                ? "已拆成兩列。沒有分到下面的文字，點格子後直接修改即可。Ctrl+Z 復原。"
                : "已修改表格。Ctrl+Z 復原。");
        }
        catch (EngineException ex)
        {
            SetStatus(ex.Message);
        }
        finally
        {
            _changing = false;
            UpdateState();
            FocusTable();
        }
    }
}
