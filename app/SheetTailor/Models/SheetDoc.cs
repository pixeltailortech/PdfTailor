using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;

namespace SheetTailor.Models;

/// <summary>One cell as the screen needs it, read from the engine's JSON (SHEETTAILOR.md 5.1).</summary>
public sealed class CellView
{
    public CellView(JsonObject json)
    {
        Json = json;
        Row = Number(json["r"]);
        Col = Number(json["c"]);
        RowSpan = Math.Max(1, Number(json["rs"], 1));
        ColSpan = Math.Max(1, Number(json["cs"], 1));
        Raw = Str(json["raw"]);
        var flags = (json["flags"] as JsonArray)?.Select(Str).ToHashSet() ?? new HashSet<string>();
        Lost = flags.Contains("lost") || Str(json["kind"]) == "lost";
        Kind = Str(json["kind"]);
        Text = Lost ? "########" : Str(json["text"]);
        Low = flags.Contains("low");
        Ambiguous = flags.Contains("ambiguous");
        Edited = flags.Contains("edited");
        if (json["box"] is JsonArray { Count: 4 } b)
            Box = new Rect(Real(b[0]), Real(b[1]), Math.Max(0, Real(b[2])), Math.Max(0, Real(b[3])));
    }

    public JsonObject Json { get; }
    public int Row { get; }
    public int Col { get; }
    public int RowSpan { get; }
    public int ColSpan { get; }
    public string Raw { get; }
    public string Text { get; }
    public string Kind { get; }
    public bool Low { get; }
    public bool Ambiguous { get; }
    public bool Lost { get; }
    public bool Edited { get; }
    /// <summary>The reading is doubtful (shown in yellow until the cell is edited).</summary>
    public bool Pending => !Lost && (Low || Ambiguous);
    /// <summary>Where it is on the picture, in picture pixels; empty when unknown.</summary>
    public Rect Box { get; }

    internal static int Number(JsonNode? n, int fallback = 0) =>
        n is JsonValue v && v.TryGetValue(out double d) ? (int)d : fallback;

    internal static double Real(JsonNode? n) => n is JsonValue v && v.TryGetValue(out double d) ? d : 0;

    internal static string Str(JsonNode? n) => n is JsonValue v && v.TryGetValue(out string? s) ? s ?? "" : "";
}

/// <summary>A total compared with the rows above it (engine command tableVerify). Ok is null
/// when a figure is missing or unreadable, so nothing can be said.</summary>
public sealed record TotalCheck(bool? Ok, string Message);

/// <summary>One of the pictures a merged table was put together from.</summary>
public sealed record PageInfo(string Label, string Image);

/// <summary>What the user chose for the chart of one table; null means "as the engine proposes".</summary>
public sealed class ChartChoice
{
    public int? Label { get; set; }
    public List<int>? Values { get; set; }
    public string Type { get; set; } = "";

    public void Reset()
    {
        Label = null;
        Values = null;
        Type = "";
    }
}

/// <summary>
/// One table being checked. The engine's JSON is the truth and goes back to the engine as it
/// is; this class reads it for the screen, records edits in it and keeps undo. Normalising
/// (numbers, dates, what is doubtful) is done by the engine only.
/// </summary>
public sealed class SheetDoc
{
    private readonly Stack<string> _undo = new();
    private readonly Stack<string> _redo = new();
    private CellView?[,] _slots = new CellView?[0, 0];
    private string[] _roles = Array.Empty<string>();
    private int[] _rowPages = Array.Empty<int>();
    private readonly Dictionary<(int Row, int Col), TotalCheck> _checks = new();
    private readonly HashSet<(int Row, int Col)> _suspects = new();
    private readonly Dictionary<(int Row, int Col), string> _masked = new();

    public SheetDoc(JsonObject json) => Read(json.ToJsonString());

    public JsonObject Json { get; private set; } = new();
    public int Rows { get; private set; }
    public int Cols { get; private set; }
    public string ImagePath { get; private set; } = "";
    public string Title { get; private set; } = "";
    public string Notes { get; private set; } = "";
    /// <summary>The pictures of a table merged from several (功能 6); empty for any other table.</summary>
    public IReadOnlyList<PageInfo> Pages { get; private set; } = Array.Empty<PageInfo>();
    public bool Paged => Pages.Count > 0;
    /// <summary>Area on the picture; the largest table is shown first.</summary>
    public double Area { get; private set; }
    public IReadOnlyList<CellView> Cells { get; private set; } = Array.Empty<CellView>();
    /// <summary>Changes with every change by the user (not with normalising), so a late answer of
    /// the engine can be recognised.</summary>
    public int Version { get; private set; }
    public int PendingCount => Cells.Count(c => c.Pending);
    public ChartChoice Chart { get; } = new();
    /// <summary>The line for the status bar; empty until checked, or with no totals to check.</summary>
    public string VerifySummary { get; private set; } = "";
    public bool HasMismatch { get; private set; }

    public TotalCheck? CheckAt(int row, int col) => _checks.GetValueOrDefault((row, col));

    /// <summary>A total that does not add up (shown in red).</summary>
    public bool Mismatch(int row, int col) => CheckAt(row, col) is { Ok: false };

    /// <summary>A doubtful cell among those that make up a wrong total: the likeliest mistake.</summary>
    public bool Suspect(int row, int col) => _suspects.Contains((row, col));

    /// <summary>The first total that does not add up, in reading order.</summary>
    public (int Row, int Col)? FirstMismatch() =>
        _checks.Where(x => x.Value.Ok == false).Select(x => x.Key).OrderBy(k => k.Row).ThenBy(k => k.Col)
            .Select(k => ((int Row, int Col)?)k).FirstOrDefault();

    /// <summary>Takes the engine's verdict on the totals, unless something changed since it was asked.</summary>
    public bool Verified(JsonObject result, int askedAtVersion)
    {
        if (askedAtVersion != Version) return false;
        ClearChecks();
        foreach (var node in result["checks"] as JsonArray ?? new JsonArray())
        {
            if (node is not JsonObject check) continue;
            bool? ok = check["ok"] is JsonValue v && v.TryGetValue(out bool b) ? b : null;
            _checks[(CellView.Number(check["row"]), CellView.Number(check["col"]))] =
                new TotalCheck(ok, CellView.Str(check["message"]));
            if (ok != false) continue;
            foreach (var at in (check["suspects"] as JsonArray)?.OfType<JsonArray>() ?? Enumerable.Empty<JsonArray>())
                if (at.Count == 2) _suspects.Add((CellView.Number(at[0]), CellView.Number(at[1])));
        }
        VerifySummary = CellView.Str(result["summary"]);
        HasMismatch = _checks.Values.Any(x => x.Ok == false);
        return true;
    }

    /// <summary>What the output would mask in a place (kinds of personal data), or null.</summary>
    public string? MaskedAt(int row, int col) => _masked.GetValueOrDefault((row, col));

    /// <summary>How many places the output would mask; -1 while not known.</summary>
    public int MaskedCount { get; private set; } = -1;

    /// <summary>Whether the title or a note above the table would be masked too.</summary>
    public bool MaskedAbove { get; private set; }

    /// <summary>Takes the engine's preview of 個資遮碼, unless something changed since it was asked.</summary>
    public bool ShowMask(JsonObject preview, int askedAtVersion)
    {
        if (askedAtVersion != Version) return false;
        _masked.Clear();
        foreach (var node in preview["cells"] as JsonArray ?? new JsonArray())
        {
            if (node is not JsonObject cell) continue;
            var kinds = (cell["types"] as JsonArray)?.Select(CellView.Str).Select(MaskSettings.NameOf);
            _masked[(CellView.Number(cell["r"]), CellView.Number(cell["c"]))] =
                string.Join("、", kinds ?? Enumerable.Empty<string>());
        }
        MaskedCount = CellView.Number(preview["count"]);
        MaskedAbove = preview["title"] is JsonValue t && t.TryGetValue(out bool titled) && titled
            || preview["meta"] is JsonArray { Count: > 0 };
        return true;
    }

    public void ClearMask()
    {
        _masked.Clear();
        MaskedCount = -1;
        MaskedAbove = false;
    }

    /// <summary>What was found about the totals no longer applies once the user changes something.</summary>
    private void ClearChecks()
    {
        _checks.Clear();
        _suspects.Clear();
        VerifySummary = "";
        HasMismatch = false;
    }

    /// <summary>The cell covering this place (a merged cell covers several), or null.</summary>
    public CellView? At(int row, int col) =>
        row >= 0 && row < Rows && col >= 0 && col < Cols ? _slots[row, col] : null;

    /// <summary>header, data, total, subtotal or ignore.</summary>
    public string Role(int row) => row >= 0 && row < _roles.Length ? _roles[row] : "data";

    public bool IsHeader(int row) => Role(row) == "header";

    /// <summary>Which of <see cref="Pages"/> a row came from; -1 for a row typed in, or one picture.</summary>
    public int PageOf(int row) =>
        row >= 0 && row < _rowPages.Length && _rowPages[row] >= 0 && _rowPages[row] < Pages.Count ? _rowPages[row] : -1;

    /// <summary>The picture file of a page; the table's own picture when it has only one.</summary>
    public string ImageOf(int page) =>
        !Paged ? ImagePath : Pages[page >= 0 && page < Pages.Count ? page : 0].Image;

    /// <summary>What the user typed into a place. The engine formats it afterwards.</summary>
    public void Edit(int row, int col, string text)
    {
        if (row < 0 || row >= Rows || col < 0 || col >= Cols) return;
        var before = Json.ToJsonString();
        var cell = At(row, col);
        JsonObject target;
        if (cell != null) target = cell.Json;
        else
        {
            target = new JsonObject
            {
                ["r"] = row, ["c"] = col, ["rs"] = 1, ["cs"] = 1, ["raw"] = "", ["conf"] = 100,
                ["box"] = new JsonArray(0, 0, 0, 0), ["decimals"] = 0,
            };
            if (Json["cells"] is not JsonArray cells) Json["cells"] = cells = new JsonArray();
            cells.Add((JsonNode)target);
        }
        var shown = text.Trim();
        target["edit"] = text;
        target["text"] = shown;
        target["kind"] = shown.Length == 0 ? "empty" : "text";
        target["flags"] = new JsonArray("edited");
        Changed(before);
    }

    /// <summary>Takes a table whose shape the engine changed (rows, columns, merged cells,
    /// row roles); undo brings the old one back. Refused when something changed meanwhile.</summary>
    public bool Replace(JsonObject changed, int askedAtVersion)
    {
        if (askedAtVersion != Version) return false;
        _undo.Push(Json.ToJsonString());
        _redo.Clear();
        ClearChecks();
        ClearMask();
        Read(changed.ToJsonString());
        Version++;
        return true;
    }

    public bool Undo() => Step(_undo, _redo);

    public bool Redo() => Step(_redo, _undo);

    /// <summary>Takes the engine's normalised table, unless something changed since it was asked.</summary>
    public bool Accept(JsonObject normalised, int askedAtVersion)
    {
        if (askedAtVersion != Version) return false;
        Read(normalised.ToJsonString());
        return true;
    }

    private bool Step(Stack<string> from, Stack<string> to)
    {
        if (from.Count == 0) return false;
        to.Push(Json.ToJsonString());
        ClearChecks();
        ClearMask();
        Read(from.Pop());
        Version++;
        return true;
    }

    private void Changed(string before)
    {
        _undo.Push(before);
        _redo.Clear();
        ClearChecks();
        ClearMask();
        Read(Json.ToJsonString());
        Version++;
    }

    private void Read(string text)
    {
        var json = (JsonObject)JsonNode.Parse(text)!;
        int rows = Math.Max(0, CellView.Number(json["rows"]));
        int cols = Math.Max(0, CellView.Number(json["cols"]));
        var slots = new CellView?[rows, cols];
        var cells = new List<CellView>();
        foreach (var node in json["cells"] as JsonArray ?? new JsonArray())
        {
            if (node is not JsonObject o) continue;
            var cell = new CellView(o);
            if (cell.Row < 0 || cell.Row >= rows || cell.Col < 0 || cell.Col >= cols) continue;
            cells.Add(cell);
            for (int r = cell.Row; r < Math.Min(rows, cell.Row + cell.RowSpan); r++)
                for (int c = cell.Col; c < Math.Min(cols, cell.Col + cell.ColSpan); c++)
                    slots[r, c] ??= cell;
        }
        if (cols != Cols) Chart.Reset(); // the chosen column numbers now mean other columns
        Json = json;
        Rows = rows;
        Cols = cols;
        _slots = slots;
        _roles = (json["rowRoles"] as JsonArray)?.Select(CellView.Str).ToArray() ?? Array.Empty<string>();
        Cells = cells.OrderBy(c => c.Row).ThenBy(c => c.Col).ToList();
        ImagePath = CellView.Str(json["image"]);
        Pages = (json["pages"] as JsonArray)?.OfType<JsonObject>()
            .Select(p => new PageInfo(CellView.Str(p["label"]), CellView.Str(p["image"])))
            .ToList() ?? new List<PageInfo>();
        _rowPages = (json["rowPages"] as JsonArray)?.Select(n => CellView.Number(n, -1)).ToArray() ?? Array.Empty<int>();
        Title = CellView.Str(json["title"]);
        // lines printed around the table; the key is empty for a line that is not "name: value"
        Notes = string.Join("　", (json["meta"] as JsonArray)?.OfType<JsonObject>()
            .Select(m => CellView.Str(m["key"]) is { Length: > 0 } key
                ? $"{key}：{CellView.Str(m["value"])}" : CellView.Str(m["value"])) ?? Enumerable.Empty<string>());
        Area = json["bounds"] is JsonArray { Count: 4 } b ? CellView.Real(b[2]) * CellView.Real(b[3]) : 0;
    }
}
