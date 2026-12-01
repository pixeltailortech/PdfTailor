using System.Collections.Generic;

namespace SheetTailor.Models;

/// <summary>One screenshot or PDF page waiting to be merged (功能 6).</summary>
public sealed class MergePiece
{
    public MergePiece(IReadOnlyList<SheetDoc> tables, string fileLabel)
    {
        Tables = tables;
        FileLabel = fileLabel;
        for (int i = 1; i < tables.Count; i++)
            if (tables[i].Area > tables[Chosen].Area) Chosen = i;
    }

    /// <summary>The tables found on it; one of them is merged.</summary>
    public IReadOnlyList<SheetDoc> Tables { get; }
    public int Chosen { get; set; }
    public SheetDoc Table => Tables[Chosen];
    /// <summary>"檔名" or "檔名 p3"; empty for a screenshot, which is named after its place in the list.</summary>
    public string FileLabel { get; }

    /// <summary>What the 來源 column will say for it, when it is number <paramref name="number"/> in the list.</summary>
    public string Label(int number) => FileLabel.Length > 0 ? FileLabel : $"第 {number} 張";
}
