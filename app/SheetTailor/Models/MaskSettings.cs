using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;

namespace SheetTailor.Models;

/// <summary>
/// What the user chose for 個資遮碼 (功能 8). One for the whole program: the conversion page and
/// the batch page show the same choice. Not kept after the program closes, so masking is never
/// on or off by surprise.
/// </summary>
public sealed class MaskSettings
{
    /// <summary>The kinds the engine knows (pii.TYPES), in its order; the last two start off
    /// (pii.DEFAULT_TYPES).</summary>
    public static readonly (string Key, string Name, bool Default)[] Kinds =
    {
        ("name", "姓名", true), ("id", "身分證／居留證", true), ("mobile", "手機", true), ("phone", "市話", true),
        ("email", "Email", true), ("address", "地址", true), ("birthday", "出生日期", true), ("card", "信用卡", true),
        ("bank", "銀行帳號", true), ("passport", "護照號碼", true), ("nhi", "健保卡號", true),
        ("ubn", "統一編號", false), ("plate", "車牌", false),
    };

    private readonly HashSet<string> _types = Kinds.Where(k => k.Default).Select(k => k.Key).ToHashSet();
    private bool _on, _log;
    private string _words = "";

    /// <summary>Anything above changed.</summary>
    public event Action? Changed;

    public bool On
    {
        get => _on;
        set
        {
            if (_on == value) return;
            _on = value;
            Changed?.Invoke();
        }
    }

    /// <summary>xlsx: add the sheet 遮碼紀錄.</summary>
    public bool Log
    {
        get => _log;
        set
        {
            if (_log == value) return;
            _log = value;
            Changed?.Invoke();
        }
    }

    /// <summary>The user's own names and words, one a line.</summary>
    public string Words
    {
        get => _words;
        set
        {
            if (_words == value) return;
            _words = value;
            Changed?.Invoke();
        }
    }

    /// <summary>What a kind is called on screen.</summary>
    public static string NameOf(string key) =>
        key == "custom" ? "自訂關鍵字" : Kinds.FirstOrDefault(k => k.Key == key).Name ?? key;

    public bool Has(string kind) => _types.Contains(kind);

    public void Set(string kind, bool on)
    {
        if (on ? _types.Add(kind) : _types.Remove(kind)) Changed?.Invoke();
    }

    private List<string> Terms() =>
        _words.Split('\n').Select(w => w.Trim()).Where(w => w.Length > 0).Distinct().ToList();

    /// <summary>Switched on with nothing to look for: no output until that is settled.</summary>
    public bool Unusable => _on && _types.Count == 0 && Terms().Count == 0;

    /// <summary>The "mask" argument of the engine; null when masking is off.</summary>
    public JsonObject? Request()
    {
        if (!_on) return null;
        return new JsonObject
        {
            ["types"] = new JsonArray(Kinds.Where(k => _types.Contains(k.Key))
                .Select(k => (JsonNode?)JsonValue.Create(k.Key)).ToArray()),
            ["terms"] = new JsonArray(Terms().Select(t => (JsonNode?)JsonValue.Create(t)).ToArray()),
            ["log"] = _log,
        };
    }
}
