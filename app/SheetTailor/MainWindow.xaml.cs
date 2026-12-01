using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using SheetTailor.Models;
using SheetTailor.Services;
using SheetTailor.Views;

namespace SheetTailor;

/// <summary>
/// Table conversion: get a picture or a PDF page, check the table next to it, take it to Excel.
/// The window is split by job: this file (start, keys, side bar), .Source (getting and reading),
/// .Table (checking and editing), .Checks (totals and charts), .Output (copy, xlsx, CSV),
/// .Mask (個資遮碼), .Merge and .Batch.
/// </summary>
public partial class MainWindow : Window
{
    private const string AppName = "SheetTailor";

    private readonly EngineClient _engine = new();
    /// <summary>Tables changed since they were last copied or written; asked about before they are lost.</summary>
    private readonly HashSet<SheetDoc> _uncopied = new();
    private List<SheetDoc> _docs = new();
    private SheetDoc? _doc;
    private bool _changing, _closing, _collapsed;
    // what the edit box shows: of which table and place, and the text it started from
    private SheetDoc? _boxDoc;
    private int _boxRow, _boxCol;
    private string _boxStart = "";

    public MainWindow()
    {
        InitializeComponent();
        Picture.Host = PictureScroll;
        Picture.CellClicked += (row, col) =>
        {
            Table.CommitEdit(false);
            Table.Focus();
            Table.Select(row, col);
        };
        Table.SelectionChanged += OnSelection;
        Table.Edited += OnEdited;
        Table.ShowRawChanged += () => RawBox.IsChecked = Table.ShowRaw;
        Table.ContextMenu = new System.Windows.Controls.ContextMenu { Style = (Style)FindResource("SheetMenu") };
        Table.ContextMenuOpening += (_, e) =>
        {
            if (!ReferenceEquals(e.OriginalSource, Table)) return; // the open cell box has a menu of its own
            if (_doc == null || _scan != null || _changing) e.Handled = true; // a busy table takes no changes
            else FillMenu(Table.ContextMenu!);
        };
        CellBox.ContextMenu = SheetGridView.TextMenu(CellBox);
        Picture.PageShown += label => PictureTitle.Text = label.Length > 0 ? $"原圖（{label}）" : "原圖";
        MergePage.PasteRequested += async () => await PasteToMerge();
        MergePage.AddRequested += async () => await AddDialog();
        MergePage.MergeRequested += async () => await MergePieces();
        MergePage.PopupChanged += PointerOverPopup;
        BatchPage.StartRequested += async () => await RunBatch();
        PdfPick.Engine = _engine;
        PdfPick.Recognise += async (path, page, region) => await ScanPage(path, page, region);
        PdfPick.Problem += message => SetStatus("無法顯示 PDF 頁面：" + message);
        // menus are windows of their own, where the shark cannot be drawn: the usual pointer there
        EventManager.RegisterClassHandler(typeof(System.Windows.Controls.ContextMenu),
            System.Windows.Controls.ContextMenu.OpenedEvent, new RoutedEventHandler((_, _) => PointerOverPopup(true)));
        EventManager.RegisterClassHandler(typeof(System.Windows.Controls.ContextMenu),
            System.Windows.Controls.ContextMenu.ClosedEvent, new RoutedEventHandler((_, _) => PointerOverPopup(false)));
        _engine.Progress += (_, stage, fraction) =>
            Dispatcher.BeginInvoke(new Action(() => ShowProgress(stage, fraction)));
        _engine.Exited += () => Dispatcher.BeginInvoke(new Action(() =>
        {
            if (!_closing) SetStatus("引擎已結束；下次操作時會自動重新啟動。");
        }));
        SetUpMask();
        UpdateState();
    }

    // ================================================================ lifecycle
    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        SharkCursor.Attach(this); // stays off when Windows animations are off
        UpdateSharkToggle();
        try
        {
            SetStatus("正在啟動引擎…");
            await _engine.StartAsync();
            EngineText.Text = $"引擎 {_engine.Version}";
            if (_scan == null && _doc == null) SetStatus("引擎已就緒。");
            var args = Environment.GetCommandLineArgs();
            if (args.Length > 1 && File.Exists(args[1])) await OpenFile(args[1], "");
        }
        catch (EngineException ex)
        {
            SetStatus("引擎無法啟動。");
            Tell(ex.Message, MessageBoxImage.Error);
        }
    }

    private async void OnClosing(object? sender, CancelEventArgs e)
    {
        CommitTyping();
        if (_uncopied.Count > 0 && !Ask("表格的修改還沒複製或輸出，確定要關閉嗎？"))
        {
            e.Cancel = true;
            return;
        }
        _closing = true;
        _scan?.Cancel();
        ClipboardImage.CleanUp();
        await _engine.DisposeAsync();
    }

    // ================================================================ keys
    private async void OnKeyDown(object sender, KeyEventArgs e)
    {
        if (_scan != null)
        {
            if (e.Key == Key.Escape) _scan.Cancel();
            e.Handled = e.Key != Key.System; // Alt+F4 still closes the window
            return;
        }
        var ctrl = (Keyboard.Modifiers & ModifierKeys.Control) != 0;
        var convert = ConvertPage.IsVisible;
        // a text box has its own Enter, copy, paste and undo
        var typing = Table.IsEditing || Keyboard.FocusedElement is System.Windows.Controls.TextBox;
        if (!ctrl && !typing && convert && _view == View.Pick && PickKey(e.Key))
        {
            e.Handled = true;
            return;
        }
        var work = convert && _view == View.Work;
        if (e.Key == Key.F8 && work)
        {
            e.Handled = true;
            NextPending();
        }
        else if (!ctrl || typing) return;
        else if (e.Key == Key.V)
        {
            e.Handled = true;
            if (convert) await PasteAsync();
            else if (MergePage.IsVisible) await PasteToMerge();
        }
        else if (e.Key == Key.O)
        {
            e.Handled = true;
            if (convert) await OpenDialog();
            else if (MergePage.IsVisible) await AddDialog();
            else BatchPage.ChooseFiles();
        }
        else if (e.Key is Key.Z or Key.Y && work)
        {
            e.Handled = true;
            await UndoRedo(e.Key == Key.Y);
        }
    }

    // ================================================================ picture
    private void OnZoomIn(object sender, RoutedEventArgs e) => Picture.Zoom *= 1.25;

    private void OnZoomOut(object sender, RoutedEventArgs e) => Picture.Zoom /= 1.25;

    private void OnFit(object sender, RoutedEventArgs e) => Picture.FitWidth();

    private void OnPictureWheel(object sender, MouseWheelEventArgs e)
    {
        if ((Keyboard.Modifiers & ModifierKeys.Control) == 0) return;
        e.Handled = true;
        var onPicture = e.GetPosition(Picture);
        var inView = e.GetPosition(PictureScroll);
        var before = Picture.Zoom;
        Picture.Zoom = before * (e.Delta > 0 ? 1.15 : 1 / 1.15);
        var grown = Picture.Zoom / before;
        PictureScroll.UpdateLayout();
        // keep the point under the mouse where it is
        PictureScroll.ScrollToHorizontalOffset(onPicture.X * grown - inView.X);
        PictureScroll.ScrollToVerticalOffset(onPicture.Y * grown - inView.Y);
    }

    // ================================================================ side bar and pointer
    private void OnNav(object sender, RoutedEventArgs e)
    {
        CommitTyping();
        ShowPage((Button)sender);
    }

    private void ShowPage(Button page)
    {
        foreach (var button in new[] { NavConvert, NavMerge, NavBatch })
            button.Tag = button == page ? "active" : null;
        var convert = page == NavConvert;
        ConvertPage.Visibility = Toolbar.Visibility = Shown(convert);
        MergePage.Visibility = Shown(page == NavMerge);
        BatchPage.Visibility = Shown(page == NavBatch);
        UpdateState();
    }

    private void OnToggleSide(object sender, RoutedEventArgs e)
    {
        _collapsed = !_collapsed;
        SideColumn.Width = new GridLength(_collapsed ? 52 : 180);
        var side = _collapsed ? 4 : 8;
        SideItems.Margin = new Thickness(side, 12, side, 12);
        NavConvert.Content = _collapsed ? "表" : "表格轉換";
        NavMerge.Content = _collapsed ? "接" : "接續合併";
        NavBatch.Content = _collapsed ? "批" : "批次處理";
        UpdateSharkToggle();
    }

    /// <summary>The shark pointer or the usual one.</summary>
    private void OnSharkToggle(object sender, RoutedEventArgs e)
    {
        if (SharkCursor.IsAttached) SharkCursor.Detach(); // restores the normal Windows pointer
        else
        {
            SharkCursor.Attach(this);
            if (!SharkCursor.IsAttached) SetStatus("Windows 的「動畫效果」已關閉，維持一般游標。");
        }
        UpdateSharkToggle();
    }

    private void UpdateSharkToggle()
    {
        var on = SharkCursor.IsAttached;
        SharkToggle.Content = _collapsed ? "🦈" : on ? "🦈  恢復一般游標" : "🦈  鯊魚游標";
        SharkToggle.ToolTip = on ? "按下後恢復成正常滑鼠游標" : "啟用鯊魚游標";
        SharkToggle.Foreground = (Brush)FindResource(on ? "SheetAccentBrush" : "SheetMutedBrush");
    }

    /// <summary>The shark hides the system pointer; over a popup the system pointer comes back.</summary>
    private void PointerOverPopup(bool open)
    {
        if (!SharkCursor.IsAttached) return;
        Mouse.OverrideCursor = !open && IsActive ? Cursors.None : null;
    }

    // ================================================================ messages
    private void SetStatus(string text) => StatusText.Text = text;

    private void Tell(string text, MessageBoxImage icon) =>
        MessageBox.Show(this, text, AppName, MessageBoxButton.OK, icon);

    private bool Ask(string text) =>
        MessageBox.Show(this, text, AppName, MessageBoxButton.YesNo, MessageBoxImage.Question) == MessageBoxResult.Yes;
}
