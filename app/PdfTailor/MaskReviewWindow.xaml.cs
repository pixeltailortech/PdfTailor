using System.Collections.ObjectModel;
using System.ComponentModel;
using System.IO;
using System.Runtime.CompilerServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Input;
using System.Windows.Media;

namespace PdfTailor;

/// <summary>
/// The names found in a batch, before anything is written: tick what to mask, untick what
/// is not a name, add what was missed. Each name shows where it appears, so a doubtful one
/// can be judged in its sentence. Nothing here goes to disk unless "記住" is ticked.
/// </summary>
public partial class MaskReviewWindow : Window
{
    private readonly ObservableCollection<NameCandidate> _all;
    private readonly Func<string, Task<NameCandidate?>> _lookup;
    private readonly string _root;

    public bool GivenOnly => GivenOnlyBox.IsChecked == true;
    public bool Remember => RememberBox.IsChecked == true;
    public IEnumerable<NameCandidate> Approved => _all.Where(c => c.Checked);

    /// <param name="lookup">counts a name the user adds in every scanned file</param>
    /// <param name="root">folder the paths are shown relative to (empty: file names)</param>
    public MaskReviewWindow(IEnumerable<NameCandidate> names, string summary, Func<string, Task<NameCandidate?>> lookup, string root)
    {
        InitializeComponent();
        _all = new ObservableCollection<NameCandidate>(names.OrderBy(c => c.Rank).ThenByDescending(c => c.Count));
        _lookup = lookup;
        _root = root;
        Summary.Text = summary;
        foreach (var c in _all) c.Root = root;
        NameList.ItemsSource = _all;
        Refresh();
        if (_all.Count > 0) NameList.SelectedIndex = 0;
    }

    private void Refresh()
    {
        var view = System.Windows.Data.CollectionViewSource.GetDefaultView(NameList.ItemsSource);
        view.Filter = PendingOnlyBox.IsChecked == true ? o => o is NameCandidate c && c.Level == "medium" : null;
        EmptyHint.Visibility = _all.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        int n = _all.Count(c => c.Checked);
        int places = _all.Where(c => c.Checked).Sum(c => c.Count);
        OkButton.Content = n == 0 ? "不遮姓名，繼續輸出" : $"確認並輸出（遮 {n} 個姓名、{places} 處）";
    }

    private void OnTick(object sender, RoutedEventArgs e) => Refresh();
    private void OnFilter(object sender, RoutedEventArgs e) => Refresh();

    private void OnAll(object sender, RoutedEventArgs e) { foreach (var c in _all) c.Checked = true; Refresh(); }
    private void OnNone(object sender, RoutedEventArgs e) { foreach (var c in _all) c.Checked = false; Refresh(); }
    private void OnSure(object sender, RoutedEventArgs e) { foreach (var c in _all) c.Checked = c.Level != "medium"; Refresh(); }

    private void OnSelect(object sender, SelectionChangedEventArgs e) => ShowContexts(NameList.SelectedItem as NameCandidate);

    private void ShowContexts(NameCandidate? c)
    {
        var doc = new FlowDocument { PagePadding = new Thickness(0), FontFamily = Contexts.FontFamily, FontSize = 14 };
        if (c == null)
        {
            DetailTitle.Text = "點選左側的姓名，這裡會列出它在文件中的位置與前後文";
            Contexts.Document = doc;
            return;
        }
        DetailTitle.Text = c.Count == 0
            ? $"「{c.Name}」在掃描的檔案中沒有找到（仍會在輸出時再找一次）"
            : $"「{c.Name}」出現 {c.Count} 處、{c.Files.Count} 個檔案" + (c.Count > c.Contexts.Count ? $"（列出前 {c.Contexts.Count} 處）" : "") + "　來源：" + c.Source;
        string? lastFile = null;
        foreach (var ctx in c.Contexts)
        {
            if (ctx.Path != lastFile)
            {
                doc.Blocks.Add(new Paragraph(new Run(c.Display(ctx.Path)) { Foreground = Brushes.SkyBlue, FontWeight = FontWeights.SemiBold })
                { Margin = new Thickness(0, doc.Blocks.Count == 0 ? 0 : 12, 0, 4) });
                lastFile = ctx.Path;
            }
            var p = new Paragraph { Margin = new Thickness(0, 0, 0, 6) };
            p.Inlines.Add(new Run((ctx.Page.Length > 0 ? $"第 {ctx.Page} 頁　" : "") + ctx.Location + "　") { Foreground = new SolidColorBrush(Color.FromRgb(0x7F, 0x90, 0xAD)), FontSize = 12 });
            // the engine marks the name with 【】
            var parts = ctx.Context.Split('【', '】');
            for (int i = 0; i < parts.Length; i++)
            {
                if (parts[i].Length == 0) continue;
                var run = new Run(parts[i]);
                if (i % 2 == 1)
                {
                    run.Background = new SolidColorBrush(Color.FromRgb(0xF5, 0xB9, 0x41));
                    run.Foreground = Brushes.Black;
                    run.FontWeight = FontWeights.SemiBold;
                }
                p.Inlines.Add(run);
            }
            doc.Blocks.Add(p);
        }
        Contexts.Document = doc;
    }

    // ---- adding a name ----------------------------------------------------------------
    private void OnAddChanged(object sender, TextChangedEventArgs e) =>
        AddHint.Visibility = AddBox.Text.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

    private async void OnAddKey(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        e.Handled = true;
        await AddName(AddBox.Text);
    }

    private async void OnAdd(object sender, RoutedEventArgs e) => await AddName(AddBox.Text);

    private async void OnAddSelection(object sender, RoutedEventArgs e)
    {
        var t = Contexts.Selection.Text.Replace("【", "").Replace("】", "").Trim();
        if (t.Length == 0) { MessageBox.Show(this, "請先在前後文中選取要加入的名字。", "PdfTailor"); return; }
        await AddName(t);
    }

    private async Task AddName(string raw)
    {
        var name = raw.Trim();
        if (name.Length < 2 || name.Length > 40)
        {
            if (name.Length > 0) MessageBox.Show(this, "姓名請輸入 2 到 40 個字。", "PdfTailor");
            return;
        }
        var existing = _all.FirstOrDefault(c => string.Equals(Squash(c.Name), Squash(name), StringComparison.OrdinalIgnoreCase));
        if (existing != null)
        {
            existing.Checked = true;
            NameList.SelectedItem = existing;
            NameList.ScrollIntoView(existing);
            AddBox.Text = "";
            Refresh();
            return;
        }
        IsEnabled = false;
        try
        {
            var c = await _lookup(name);
            if (c == null) return;
            c.Root = _root;
            c.Checked = true;
            _all.Insert(0, c);
            NameList.SelectedItem = c;
            NameList.ScrollIntoView(c);
            AddBox.Text = "";
            Refresh();
        }
        finally { IsEnabled = true; }
    }

    private static string Squash(string s) => new string(s.Where(ch => !char.IsWhiteSpace(ch)).ToArray());

    // ---- closing ------------------------------------------------------------------------
    private void OnOk(object sender, RoutedEventArgs e) => DialogResult = true;
    private void OnCancel(object sender, RoutedEventArgs e) => DialogResult = false;

    private void OnKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Escape) { e.Handled = true; DialogResult = false; }
        else if (e.Key == Key.Space && Keyboard.FocusedElement is not TextBox && NameList.SelectedItem is NameCandidate c && !ReferenceEquals(Keyboard.FocusedElement, Contexts))
        {
            e.Handled = true;
            c.Checked = !c.Checked;
            Refresh();
        }
    }
}

public sealed record NameContext(string Path, string Page, string Location, string Context);

/// <summary>A possible name in the batch: how it was found, how often, and where.</summary>
public sealed class NameCandidate : INotifyPropertyChanged
{
    public NameCandidate(string name, string source, double score, string level)
    {
        Name = name;
        Source = source;
        Score = score;
        Level = level;   // high | medium | manual | remembered
    }

    public string Name { get; }
    public string Source { get; set; }
    public double Score { get; }
    public string Level { get; set; }
    public int Count { get; set; }
    public Dictionary<string, int> Files { get; set; } = new();
    public List<NameContext> Contexts { get; set; } = new();
    public string Root { get; set; } = "";

    private bool _checked;
    public bool Checked
    {
        get => _checked;
        set { if (_checked == value) return; _checked = value; Changed(); }
    }

    public int Rank => Level switch { "manual" => 0, "remembered" => 1, "high" => 2, _ => 3 };

    public string Where => Count == 0 ? "文件中沒有找到" : $"{Count} 處 · {Files.Count} 個檔案：" + string.Join("、", Files.Keys.Take(3).Select(Display)) + (Files.Count > 3 ? "…" : "");

    public string Display(string path) => Root.Length > 0 ? Path.GetRelativePath(Root, path) : Path.GetFileName(path);

    public string Badge => Level switch
    {
        "high" => "確定",
        "manual" => "手動新增",
        "remembered" => "記住的名單",
        _ => Score >= 0.75 ? "很可能" : "待確認",
    };

    public string SourceTip => Level == "medium" ? $"{Source}（相似度 {Score:0.00}）" : Source;

    private static readonly Brush Green = Frozen(0x65, 0xE6, 0xAD), Amber = Frozen(0xF5, 0xB9, 0x41), Cyan = Frozen(0x52, 0xE2, 0xFF),
        Violet = Frozen(0xB9, 0x9C, 0xFF), Pale = Frozen(0xF5, 0xD4, 0x8A);

    private static Brush Frozen(byte r, byte g, byte b)
    {
        var br = new SolidColorBrush(Color.FromRgb(r, g, b));
        br.Freeze();
        return br;
    }

    public Brush BadgeBrush => Level switch { "high" => Green, "manual" => Cyan, "remembered" => Violet, _ => Score >= 0.75 ? Pale : Amber };

    public event PropertyChangedEventHandler? PropertyChanged;
    private void Changed([CallerMemberName] string? name = null) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
