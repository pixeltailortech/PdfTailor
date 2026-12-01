using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;

namespace SheetTailor.Services;

/// <summary>Puts a table on the clipboard so that Excel pastes it as cells: tab-separated text
/// and "HTML Format", which keeps merged cells and number formats.</summary>
public static class ExcelClipboard
{
    public static bool Set(string tsv, string html)
    {
        var data = new DataObject();
        data.SetData(DataFormats.UnicodeText, tsv);
        // handed over as bytes: the format is defined as UTF-8
        data.SetData(DataFormats.Html, new MemoryStream(HtmlFormat(html)));
        for (int attempt = 0; attempt < 8; attempt++)
        {
            try
            {
                Clipboard.SetDataObject(data, true);
                return true;
            }
            catch (ExternalException) { Thread.Sleep(80); } // another program is holding the clipboard
        }
        return false;
    }

    /// <summary>The CF_HTML wrapper: a header giving the byte positions of the document and
    /// of the fragment inside it.</summary>
    private static byte[] HtmlFormat(string fragment)
    {
        const string header = "Version:0.9\r\nStartHTML:{0:D10}\r\nEndHTML:{1:D10}\r\n"
                              + "StartFragment:{2:D10}\r\nEndFragment:{3:D10}\r\n";
        const string before = "<html>\r\n<head><meta charset=\"utf-8\"></head>\r\n<body>\r\n<!--StartFragment-->";
        const string after = "<!--EndFragment-->\r\n</body>\r\n</html>";
        var culture = CultureInfo.InvariantCulture;
        int startHtml = Encoding.UTF8.GetByteCount(string.Format(culture, header, 0, 0, 0, 0));
        int startFragment = startHtml + Encoding.UTF8.GetByteCount(before);
        int endFragment = startFragment + Encoding.UTF8.GetByteCount(fragment);
        int endHtml = endFragment + Encoding.UTF8.GetByteCount(after);
        var text = string.Format(culture, header, startHtml, endHtml, startFragment, endFragment)
                   + before + fragment + after;
        return Encoding.UTF8.GetBytes(text + "\0");
    }
}
