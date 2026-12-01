using System;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Media.Animation;
using SheetTailor.Models;

namespace SheetTailor.Views;

/// <summary>The switch of 個資遮碼 and, when it is on, what to look for. Two of these (conversion
/// and batch pages) show the same <see cref="MaskSettings"/>.</summary>
public partial class MaskPanel : UserControl
{
    private readonly Dictionary<string, ToggleButton> _chips = new();
    private MaskSettings? _settings;
    private bool _showing; // while the controls are being set from the settings

    public MaskPanel()
    {
        InitializeComponent();
        WordsBox.ContextMenu = SheetGridView.TextMenu(WordsBox);
        foreach (var (key, name, _) in MaskSettings.Kinds)
        {
            var chip = new ToggleButton
            {
                Content = name, Style = (Style)FindResource("SheetChip"), Focusable = false,
                Margin = new Thickness(0, 0, 6, 6),
            };
            chip.Click += (_, _) => _settings?.Set(key, chip.IsChecked == true);
            _chips[key] = chip;
            Chips.Children.Add(chip);
        }
    }

    public void Use(MaskSettings settings)
    {
        _settings = settings;
        settings.Changed += Reflect;
        Reflect();
    }

    /// <summary>A line about the table on screen; empty for none.</summary>
    public void Tell(string text, bool warning)
    {
        SummaryText.Text = text;
        SummaryText.Foreground = (Brush)FindResource(warning ? "SheetPendingBrush" : "SheetTextBrush");
    }

    private void Reflect()
    {
        var settings = _settings;
        if (settings == null) return;
        var was = _showing;
        _showing = true;
        OnBox.IsChecked = settings.On;
        LogBox.IsChecked = settings.Log;
        foreach (var (key, chip) in _chips) chip.IsChecked = settings.Has(key);
        if (WordsBox.Text != settings.Words) WordsBox.Text = settings.Words;
        var opening = settings.On && Details.Visibility != Visibility.Visible;
        Details.Visibility = settings.On ? Visibility.Visible : Visibility.Collapsed;
        if (opening) Details.BeginAnimation(OpacityProperty, new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(220)));
        if (settings.Unusable) Tell("請至少選一種類型，或填入要遮的姓名／關鍵字。", true);
        else Tell("", false); // the window then says what it found in the table on screen
        _showing = was;
    }

    private void OnSwitch(object sender, RoutedEventArgs e)
    {
        if (_settings != null) _settings.On = OnBox.IsChecked == true;
    }

    private void OnLog(object sender, RoutedEventArgs e)
    {
        if (_settings != null) _settings.Log = LogBox.IsChecked == true;
    }

    private void OnWords(object sender, TextChangedEventArgs e)
    {
        if (!_showing && _settings != null) _settings.Words = WordsBox.Text;
    }
}
