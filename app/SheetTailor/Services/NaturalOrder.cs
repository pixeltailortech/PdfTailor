using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;

namespace SheetTailor.Services;

/// <summary>Files by name with the numbers in them counted: 2 comes before 10.</summary>
public static class NaturalOrder
{
    public static IEnumerable<string> ByName(IEnumerable<string> paths) =>
        paths.OrderBy(p => Regex.Replace(Path.GetFileName(p), @"\d+", m => m.Value.PadLeft(20, '0')),
            StringComparer.CurrentCultureIgnoreCase);
}
