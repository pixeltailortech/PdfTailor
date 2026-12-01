using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Controls;

namespace SheetTailor.Views;

/// <summary>Which pages of a PDF to add to a merge: "1-3,5".</summary>
public partial class PageRangeDialog : Window
{
    private readonly int _count;

    public PageRangeDialog(string path, int count)
    {
        InitializeComponent();
        _count = count;
        FileText.Text = Path.GetFileName(path);
        CountText.Text = $"這份 PDF 共 {count} 頁。要加入哪幾頁？例如 1-3,5（每頁自動找表格，依頁碼順序加入）。";
        PagesBox.Text = $"1-{count}";
        Loaded += (_, _) =>
        {
            PagesBox.Focus();
            PagesBox.SelectAll();
        };
    }

    /// <summary>The pages chosen, in order, each once.</summary>
    public IReadOnlyList<int> Pages { get; private set; } = Array.Empty<int>();

    /// <summary>"1-3,5" → 1 2 3 5; full-width digits and Chinese commas are accepted. Null when it
    /// cannot be understood or names a page the file does not have.</summary>
    private static List<int>? Parse(string text, int count)
    {
        var plain = new string(text.Select(c => c switch
        {
            >= '０' and <= '９' => (char)(c - '０' + '0'),
            '，' or '、' or ';' or '；' => ',',
            '－' or '—' or '–' or '～' or '~' => '-',
            _ => c,
        }).Where(c => !char.IsWhiteSpace(c)).ToArray());
        var pages = new SortedSet<int>();
        foreach (var part in plain.Split(',', StringSplitOptions.RemoveEmptyEntries))
        {
            var ends = part.Split('-');
            if (ends.Length > 2 || !int.TryParse(ends[0], out var from)) return null;
            var to = from;
            if (ends.Length == 2 && !int.TryParse(ends[1], out to)) return null;
            if (from < 1 || to > count || to < from) return null;
            for (int p = from; p <= to; p++) pages.Add(p);
        }
        return pages.Count > 0 ? pages.ToList() : null;
    }

    private void OnTyped(object sender, TextChangedEventArgs e)
    {
        var pages = Parse(PagesBox.Text, _count);
        WarningText.Text = pages == null ? $"請輸入 1 到 {_count} 之間的頁碼，例如 1-3,5。" : $"共 {pages.Count} 頁。";
        AddButton.IsEnabled = pages != null;
    }

    private void OnAdd(object sender, RoutedEventArgs e)
    {
        if (Parse(PagesBox.Text, _count) is not { } pages) return;
        Pages = pages;
        DialogResult = true;
    }
}
