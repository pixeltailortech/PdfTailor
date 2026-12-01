using System;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using SheetTailor.Models;

namespace SheetTailor.Views;

/// <summary>
/// The editable table. It draws the cells itself and lays one text box over the cell being
/// edited: double-click, F2 or just typing; Alt+Enter starts a new line inside the cell.
/// A merged cell shows its value from its top-left place; the places it covers are shaded and
/// cannot be edited.
/// </summary>
public sealed class SheetGridView : Canvas
{
    private const double RowHeight = 30, LineHeight = 19, MinColumn = 56, MaxColumn = 300, Pad = 8, FontPoints = 13;
    private const double LockRoom = 12; // kept free of text in a cell that will be masked
    private static readonly Typeface Normal = new(new FontFamily("Segoe UI, Microsoft JhengHei UI"),
        FontStyles.Normal, FontWeights.Normal, FontStretches.Normal);
    private static readonly Typeface Bold = new(new FontFamily("Segoe UI, Microsoft JhengHei UI"),
        FontStyles.Normal, FontWeights.Bold, FontStretches.Normal);

    private readonly TextBox _editor;
    private readonly ToolTip _tip = new() { Placement = System.Windows.Controls.Primitives.PlacementMode.Mouse };
    private SheetDoc? _doc;
    private double[] _x = { 0 };
    private double[] _y = { 0 };
    private int _editRow, _editCol;
    private string _editStart = "";
    private double _editHeight;
    private (int Row, int Col) _hover = (-1, -1);

    public SheetGridView()
    {
        Focusable = true;
        FocusVisualStyle = null;
        SnapsToDevicePixels = true;
        _editor = new TextBox
        {
            Visibility = Visibility.Collapsed,
            FontFamily = new FontFamily("Segoe UI, Microsoft JhengHei UI"),
            FontSize = FontPoints,
            Padding = new Thickness(5, 3, 5, 3),
            BorderThickness = new Thickness(2),
            VerticalContentAlignment = VerticalAlignment.Center,
            AcceptsReturn = true, // shows the lines; the Enter key itself is taken in OnEditorKey
        };
        _editor.TextChanged += (_, _) => Grow();
        _editor.ContextMenu = TextMenu(_editor);
        _editor.SetResourceReference(Control.BorderBrushProperty, "SheetAccentBrush");
        _editor.PreviewKeyDown += OnEditorKey;
        _editor.LostKeyboardFocus += (_, e) =>
        {
            // the text box's own copy / paste menu (spelled out: this class has a ContextMenu property)
            if (e.NewFocus is System.Windows.Controls.ContextMenu or System.Windows.Controls.MenuItem) return;
            CommitEdit(false);
        };
        Children.Add(_editor);
    }

    private bool _raw;

    /// <summary>Shows what was read instead of the tidied value (SHEETTAILOR.md 功能 2).
    /// Editing a cell goes back to the values.</summary>
    public bool ShowRaw
    {
        get => _raw;
        set
        {
            if (_raw == value) return;
            _raw = value;
            Refresh();
            ShowRawChanged?.Invoke();
        }
    }

    public event Action? ShowRawChanged;

    private string Written(CellView cell) => _raw && !cell.Lost ? cell.Raw : cell.Text;

    public int SelectedRow { get; private set; }
    public int SelectedCol { get; private set; }
    public bool IsEditing => _editor.Visibility == Visibility.Visible;

    public event Action? SelectionChanged;
    /// <summary>The user changed the text of a place: table, row, column, new text.</summary>
    public event Action<SheetDoc, int, int, string>? Edited;

    // ================================================================ content
    public void Show(SheetDoc? doc)
    {
        CommitEdit(false);
        _doc = doc;
        SelectedRow = SelectedCol = 0;
        Refresh();
    }

    /// <summary>The table changed: measure the columns again and redraw.</summary>
    public void Refresh()
    {
        // rows or columns may have gone, or the selected place may now lie inside a merged cell
        if (_doc is { Rows: > 0, Cols: > 0 })
        {
            SelectedRow = Math.Clamp(SelectedRow, 0, _doc.Rows - 1);
            SelectedCol = Math.Clamp(SelectedCol, 0, _doc.Cols - 1);
            var cell = _doc.At(SelectedRow, SelectedCol);
            if (cell != null) (SelectedRow, SelectedCol) = (cell.Row, cell.Col);
        }
        MeasureCells();
        InvalidateMeasure();
        InvalidateVisual();
    }

    public void Select(int row, int col)
    {
        if (_doc == null || _doc.Rows == 0 || _doc.Cols == 0) return;
        row = Math.Clamp(row, 0, _doc.Rows - 1);
        col = Math.Clamp(col, 0, _doc.Cols - 1);
        var cell = _doc.At(row, col);
        if (cell != null) { row = cell.Row; col = cell.Col; } // a covered place selects its merged cell
        SelectedRow = row;
        SelectedCol = col;
        InvalidateVisual();
        if (row < _y.Length - 1 && col < _x.Length - 1) BringIntoView(Area(row, col));
        SelectionChanged?.Invoke();
    }

    private void MeasureCells()
    {
        if (_doc == null) { _x = new double[] { 0 }; _y = new double[] { 0 }; return; }
        var widths = Enumerable.Repeat(MinColumn, _doc.Cols).ToArray();
        var heights = Enumerable.Repeat(RowHeight, _doc.Rows).ToArray();
        foreach (var cell in _doc.Cells)
        {
            var value = Written(cell);
            if (value.Length == 0) continue;
            var lines = value.Count(ch => ch == '\n') + 1;
            if (cell.RowSpan == 1) heights[cell.Row] = Math.Max(heights[cell.Row], lines * LineHeight + 11);
            if (cell.ColSpan != 1) continue;
            var text = Format(value, _doc.IsHeader(cell.Row) ? Bold : Normal, Brushes.White);
            var room = _doc.MaskedAt(cell.Row, cell.Col) != null ? LockRoom : 0;
            widths[cell.Col] = Math.Max(widths[cell.Col],
                Math.Min(MaxColumn, Math.Ceiling(text.Width) + 2 * Pad + 2 + room));
        }
        _x = Edges(widths);
        _y = Edges(heights);
    }

    private static double[] Edges(double[] sizes)
    {
        var edges = new double[sizes.Length + 1];
        for (int i = 0; i < sizes.Length; i++) edges[i + 1] = edges[i] + sizes[i];
        return edges;
    }

    protected override Size MeasureOverride(Size constraint)
    {
        base.MeasureOverride(constraint);
        double width = _x[^1] + 1, height = _y[^1] + 1;
        if (IsEditing) // a box that grew past the last row can still be scrolled into view
        {
            width = Math.Max(width, GetLeft(_editor) + _editor.Width);
            height = Math.Max(height, GetTop(_editor) + _editor.Height);
        }
        return new Size(width, height);
    }

    /// <summary>The rectangle of a place, or of the whole merged cell that starts there.</summary>
    private Rect Area(int row, int col)
    {
        var cell = _doc?.At(row, col);
        int rows = 1, cols = 1;
        if (cell != null && cell.Row == row && cell.Col == col)
        {
            rows = Math.Min(cell.RowSpan, _y.Length - 1 - row);
            cols = Math.Min(cell.ColSpan, _x.Length - 1 - col);
        }
        return new Rect(_x[col], _y[row], _x[col + cols] - _x[col], _y[row + rows] - _y[row]);
    }

    // ================================================================ drawing
    private FormattedText Format(string text, Typeface face, Brush brush) =>
        new(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, face, FontPoints, brush,
            VisualTreeHelper.GetDpi(this).PixelsPerDip);

    private Brush Theme(string key) => (Brush)FindResource(key);

    protected override void OnRender(DrawingContext dc)
    {
        base.OnRender(dc);
        var doc = _doc;
        if (doc == null || doc.Rows == 0 || doc.Cols == 0
            || _x.Length != doc.Cols + 1 || _y.Length != doc.Rows + 1) return;

        Brush normal = Theme("SheetCellBrush"), pending = Theme("SheetPendingBrush"), lost = Theme("SheetLostBrush"),
            covered = Theme("SheetCoveredBrush"), ink = Theme("SheetTextBrush"), muted = Theme("SheetMutedBrush"),
            pendingInk = Theme("SheetPendingTextBrush"), lostInk = Theme("SheetLostTextBrush"),
            wrong = Theme("SheetMismatchBrush"), wrongInk = Theme("SheetMismatchTextBrush");

        // backgrounds
        for (int r = 0; r < doc.Rows; r++)
            for (int c = 0; c < doc.Cols; c++)
            {
                var cell = doc.At(r, c);
                bool isCovered = cell != null && (cell.Row != r || cell.Col != c);
                var fill = isCovered ? covered : cell == null ? normal : doc.Mismatch(r, c) ? wrong
                    : cell.Pending ? pending : cell.Lost ? lost : normal;
                dc.DrawRectangle(fill, null, new Rect(_x[c], _y[r], _x[c + 1] - _x[c], _y[r + 1] - _y[r]));
            }

        // grid lines, on half pixels so that they stay sharp
        var line = new Pen(Theme("SheetLineBrush"), 1);
        foreach (var x in _x) dc.DrawLine(line, new Point(x + 0.5, 0), new Point(x + 0.5, _y[^1] + 1));
        foreach (var y in _y) dc.DrawLine(line, new Point(0, y + 0.5), new Point(_x[^1] + 1, y + 0.5));

        // text; a merged cell may use the whole width it covers
        var textRight = new double[doc.Rows];
        foreach (var cell in doc.Cells)
        {
            var value = Written(cell);
            if (value.Length == 0) continue;
            var area = Area(cell.Row, cell.Col);
            var header = doc.IsHeader(cell.Row);
            var plain = doc.Role(cell.Row) == "ignore" ? muted : ink; // a row left out of the output
            var brush = doc.Mismatch(cell.Row, cell.Col) ? wrongInk
                : cell.Pending ? pendingInk : cell.Lost ? lostInk : plain;
            var text = Format(value, header ? Bold : Normal, brush);
            var room = doc.MaskedAt(cell.Row, cell.Col) != null ? LockRoom : 0;
            text.MaxTextWidth = Math.Max(1, area.Width - 2 * Pad - room);
            text.MaxTextHeight = Math.Max(LineHeight, area.Height - 4);
            text.Trimming = TextTrimming.CharacterEllipsis;
            var figures = cell.Kind is "number" or "percent";
            text.TextAlignment = header ? TextAlignment.Center : figures ? TextAlignment.Right : TextAlignment.Left;
            dc.DrawText(text, new Point(area.X + Pad, area.Y + Math.Max(2, (area.Height - text.Height) / 2)));
            if (cell.ColSpan > 1)
                textRight[cell.Row] = header || figures ? area.Right : area.X + Pad + text.Width;
        }

        // the mark of a covered place, where no text runs over it
        for (int r = 0; r < doc.Rows; r++)
            for (int c = 0; c < doc.Cols; c++)
            {
                var cell = doc.At(r, c);
                if (cell == null || cell.Row == r && cell.Col == c) continue;
                if (cell.Row == r && _x[c] < textRight[r]) continue;
                var mark = Format("⇱", Normal, muted);
                dc.DrawText(mark, new Point(_x[c] + (_x[c + 1] - _x[c] - mark.Width) / 2,
                    _y[r] + (_y[r + 1] - _y[r] - mark.Height) / 2));
            }

        // doubtful cells that may be why a total is wrong: a heavy frame
        var heavy = new Pen(wrong, 3);
        foreach (var cell in doc.Cells)
            if (doc.Suspect(cell.Row, cell.Col)) dc.DrawRectangle(null, heavy, Inset(Area(cell.Row, cell.Col), 2));

        // a small lock in the corner of what the output will mask (個資遮碼); the value stays on screen
        var lockInk = new Pen(muted, 1.4);
        var backing = Theme("SheetCellBrush");
        foreach (var cell in doc.Cells)
        {
            if (doc.MaskedAt(cell.Row, cell.Col) == null) continue;
            var area = Area(cell.Row, cell.Col);
            dc.PushTransform(new TranslateTransform(area.Right - 13, area.Y + 2));
            dc.DrawRoundedRectangle(backing, null, new Rect(0, 0, 12, 13), 3, 3); // so it shows on yellow and red too
            dc.DrawGeometry(null, lockInk, Shackle);
            dc.DrawRectangle(muted, null, new Rect(2, 6, 8, 5.5));
            dc.Pop();
        }

        // selection: blue frame with a dark line inside, so it shows on yellow too
        var selected = Area(Math.Min(SelectedRow, doc.Rows - 1), Math.Min(SelectedCol, doc.Cols - 1));
        dc.DrawRectangle(null, new Pen(Theme("SheetAccentBrush"), 2), Inset(selected, 1));
        dc.DrawRectangle(null, new Pen(Theme("SheetCellBrush"), 1), Inset(selected, 2.5));
    }

    private static readonly Geometry Shackle = Geometry.Parse("M 3.5,6 L 3.5,4.5 A 2.5,2.5 0 0 1 8.5,4.5 L 8.5,6");

    private static Rect Inset(Rect r, double by) =>
        new(r.X + by, r.Y + by, Math.Max(0, r.Width - 2 * by + 1), Math.Max(0, r.Height - 2 * by + 1));

    // ================================================================ editing
    /// <summary>Opens the box on the selected cell. With <paramref name="typed"/> that text
    /// replaces what the cell says, as when one simply starts typing in a spreadsheet.</summary>
    public void BeginEdit(string? typed = null)
    {
        if (_doc == null || IsEditing || _doc.Rows == 0 || _doc.Cols == 0) return;
        ShowRaw = false; // what is typed replaces the value, so the value has to be on screen
        _editRow = SelectedRow;
        _editCol = SelectedCol;
        var cell = _doc.At(_editRow, _editCol);
        _editStart = cell?.Text ?? "";
        var area = Area(_editRow, _editCol);
        SetLeft(_editor, area.X);
        SetTop(_editor, area.Y);
        _editor.Width = Math.Max(area.Width + 1, 140);
        _editHeight = Math.Max(area.Height + 1, 30);
        _editor.Text = typed ?? _editStart;
        _editor.Visibility = Visibility.Visible;
        Grow();
        if (typed != null)
        {
            UpdateLayout(); // the very next key must already go into the box
            FocusEditor(false);
        }
        else // after the click that opened it has been handled
            Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() => FocusEditor(true)));
    }

    private void FocusEditor(bool selectAll)
    {
        if (!IsEditing) return;
        _editor.Focus();
        if (selectAll) _editor.SelectAll();
        else _editor.CaretIndex = _editor.Text.Length;
    }

    /// <summary>The box is as tall as its lines, and at least as tall as the cell.</summary>
    private void Grow()
    {
        if (!IsEditing) return;
        var lines = _editor.Text.Count(ch => ch == '\n') + 1;
        _editor.Height = Math.Max(_editHeight, lines * LineHeight + 14);
        InvalidateMeasure();
    }

    /// <summary>Alt+Enter: a new line where the caret is.</summary>
    internal static void InsertBreak(TextBox box)
    {
        var at = box.SelectionStart;
        box.SelectedText = "\n";
        box.Select(at + 1, 0);
    }

    /// <summary>Cut, copy and paste for a text box, dark like the rest (the stock menu is light,
    /// and the shared white text cannot be read on it).</summary>
    internal static System.Windows.Controls.ContextMenu TextMenu(TextBox box)
    {
        var menu = new System.Windows.Controls.ContextMenu();
        menu.SetResourceReference(StyleProperty, "SheetMenu");
        foreach (var (header, command) in new[]
                 {
                     ("剪下", ApplicationCommands.Cut), ("複製", ApplicationCommands.Copy),
                     ("貼上", ApplicationCommands.Paste), ("全選", ApplicationCommands.SelectAll),
                 })
        {
            var item = new System.Windows.Controls.MenuItem { Header = header, Command = command, CommandTarget = box };
            item.SetResourceReference(StyleProperty, "SheetMenuItem");
            menu.Items.Add(item);
        }
        return menu;
    }

    /// <summary>One kind of line break, whatever the box or the clipboard brought.</summary>
    internal static string Lines(string text) => text.Replace("\r\n", "\n").Replace('\r', '\n');

    /// <summary>Takes what was typed. <paramref name="refocus"/> gives the keyboard back to the table.</summary>
    public void CommitEdit(bool refocus)
    {
        if (!IsEditing) return;
        var doc = _doc;
        var text = Lines(_editor.Text);
        _editor.Visibility = Visibility.Collapsed;
        InvalidateMeasure();
        if (refocus) Focus();
        if (doc != null && text != _editStart) Edited?.Invoke(doc, _editRow, _editCol, text);
    }

    private void CancelEdit()
    {
        _editor.Visibility = Visibility.Collapsed;
        InvalidateMeasure();
        Focus();
    }

    private void OnEditorKey(object sender, KeyEventArgs e)
    {
        bool shift = (Keyboard.Modifiers & ModifierKeys.Shift) != 0;
        if (e.Key == Key.System && e.SystemKey == Key.Enter) InsertBreak(_editor);
        else if (e.Key == Key.Enter)
        {
            CommitEdit(true);
            Move(shift ? -1 : 1, 0);
        }
        else if (e.Key == Key.Tab)
        {
            CommitEdit(true);
            Move(0, shift ? -1 : 1);
        }
        else if (e.Key == Key.Escape) CancelEdit();
        else return;
        e.Handled = true;
    }

    // ================================================================ keyboard and mouse
    /// <summary>The next cell down (rows &gt; 0), up, right or left of the selected one.</summary>
    public void Move(int rows, int cols)
    {
        var cell = _doc?.At(SelectedRow, SelectedCol);
        // step over the whole of a merged cell
        int row = SelectedRow + (rows > 0 ? cell?.RowSpan ?? 1 : rows);
        int col = SelectedCol + (cols > 0 ? cell?.ColSpan ?? 1 : cols);
        if (_doc == null || row >= _doc.Rows || col >= _doc.Cols) return;
        Select(row, col);
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        base.OnKeyDown(e);
        if (e.Handled || IsEditing || _doc == null) return;
        bool shift = (Keyboard.Modifiers & ModifierKeys.Shift) != 0;
        if ((Keyboard.Modifiers & (ModifierKeys.Control | ModifierKeys.Alt)) != 0) return;
        switch (e.Key)
        {
            case Key.Up: Move(-1, 0); break;
            case Key.Down: Move(1, 0); break;
            case Key.Left: Move(0, -1); break;
            case Key.Right: Move(0, 1); break;
            case Key.Enter: Move(shift ? -1 : 1, 0); break;
            case Key.Tab: Move(0, shift ? -1 : 1); break;
            case Key.Home: Select(SelectedRow, 0); break;
            case Key.End: Select(SelectedRow, _doc.Cols - 1); break;
            case Key.F2: BeginEdit(); break;
            case Key.Back: BeginEdit(""); break;
            case Key.Delete:
                if ((_doc.At(SelectedRow, SelectedCol)?.Text.Length ?? 0) > 0)
                    Edited?.Invoke(_doc, SelectedRow, SelectedCol, "");
                break;
            default: return;
        }
        e.Handled = true;
    }

    /// <summary>Typing on a selected cell edits it.</summary>
    protected override void OnTextInput(TextCompositionEventArgs e)
    {
        base.OnTextInput(e);
        if (e.Handled || IsEditing || _doc == null || e.Text.Length == 0 || char.IsControl(e.Text[0])) return;
        BeginEdit(e.Text);
        e.Handled = true;
    }

    private bool Locate(Point p, out int row, out int col)
    {
        row = col = -1;
        if (_doc == null) return false;
        for (int r = 0; r < _y.Length - 1; r++) if (p.Y >= _y[r] && p.Y < _y[r + 1]) { row = r; break; }
        for (int c = 0; c < _x.Length - 1; c++) if (p.X >= _x[c] && p.X < _x[c + 1]) { col = c; break; }
        return row >= 0 && col >= 0;
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonDown(e);
        if (ReferenceEquals(e.OriginalSource, _editor) || !Locate(e.GetPosition(this), out var row, out var col)) return;
        CommitEdit(false);
        Focus();
        Select(row, col);
        if (e.ClickCount == 2) BeginEdit();
        e.Handled = true;
    }

    // the menu opens on the cell under the mouse (the event is left unhandled for that)
    protected override void OnMouseRightButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseRightButtonDown(e);
        if (IsEditing && _editor.IsMouseOver || !Locate(e.GetPosition(this), out var row, out var col)) return;
        CommitEdit(false);
        Focus();
        Select(row, col);
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        var at = Locate(e.GetPosition(this), out var row, out var col) ? (row, col) : (-1, -1);
        if (at == _hover) return;
        _hover = at;
        var cell = _doc?.At(at.Item1, at.Item2);
        string? hint = null;
        if (cell != null && (cell.Row != at.Item1 || cell.Col != at.Item2)) hint = "合併儲存格";
        else if (cell != null && _doc!.CheckAt(cell.Row, cell.Col) is { Ok: false } check) hint = check.Message;
        else if (cell is { Lost: true }) hint = "原圖資料遺失，請在 Excel 拉寬欄位後重新截圖";
        else if (cell != null && _doc!.MaskedAt(cell.Row, cell.Col) is { } masked) hint = "輸出時遮碼：" + masked;
        _tip.IsOpen = false;
        if (hint == null || IsEditing) return;
        _tip.PlacementTarget = this;
        _tip.Content = hint;
        _tip.IsOpen = true;
    }

    protected override void OnMouseLeave(MouseEventArgs e)
    {
        base.OnMouseLeave(e);
        _hover = (-1, -1);
        _tip.IsOpen = false;
    }
}
