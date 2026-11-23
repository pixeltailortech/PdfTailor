using System.IO;
using System.Runtime.InteropServices;

namespace PdfTailor;

public sealed class OfficeConvertException : Exception
{
    public OfficeConvertException(string message, Exception? inner = null) : base(message, inner) { }
}

/// <summary>
/// Old binary Office files (.doc / .xls) through the Word or Excel installed on this
/// computer: saved as Open XML for masking, and the masked copy saved back to the old
/// format. Late-bound COM, so nothing is needed at build time and a computer without Office
/// just gets a clear message. Each call runs on its own STA thread with the application
/// hidden, alerts off and a dummy password, so a protected file fails instead of waiting
/// on a dialog nobody sees.
/// </summary>
public static class OfficeConvert
{
    public static Task ToOpenXmlAsync(string src, string dst) => RunSta(() => Convert(src, dst, toLegacy: false));
    public static Task ToLegacyAsync(string src, string dst) => RunSta(() => Convert(src, dst, toLegacy: true));

    private static Task RunSta(Action work)
    {
        var tcs = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var t = new Thread(() =>
        {
            try { work(); tcs.SetResult(); }
            catch (Exception ex) { tcs.SetException(ex); }
        });
        t.SetApartmentState(ApartmentState.STA);
        t.IsBackground = true;
        t.Start();
        return tcs.Task;
    }

    private static void Convert(string src, string dst, bool toLegacy)
    {
        var ext = Path.GetExtension(toLegacy ? dst : src).ToLowerInvariant();
        bool word = ext is ".doc" or ".docx";
        var appName = word ? "Word" : "Excel";
        var type = Type.GetTypeFromProgID(word ? "Word.Application" : "Excel.Application");
        if (type == null)
            throw new OfficeConvertException($"處理 {ext} 舊格式需要 Microsoft {appName}，這台電腦沒有安裝。可先另存為 {(word ? ".docx" : ".xlsx")} 再遮碼。");
        dynamic? app = null;
        try
        {
            app = Activator.CreateInstance(type);
            if (app == null) throw new OfficeConvertException($"無法啟動 Microsoft {appName}。");
            app.Visible = false;
            if (word)
            {
                app.DisplayAlerts = 0;   // wdAlertsNone
                dynamic doc = app.Documents.Open(FileName: src, ConfirmConversions: false, ReadOnly: true, AddToRecentFiles: false,
                                                 PasswordDocument: "\u0001", Visible: false);
                try { doc.SaveAs2(FileName: dst, FileFormat: toLegacy ? 0 : 16); }   // wdFormatDocument / wdFormatDocumentDefault
                finally { doc.Close(SaveChanges: 0); }
            }
            else
            {
                app.DisplayAlerts = false;
                app.AskToUpdateLinks = false;
                app.EnableEvents = false;
                dynamic wb = app.Workbooks.Open(Filename: src, UpdateLinks: 0, ReadOnly: true, Password: "\u0001", AddToMru: false);
                try { wb.SaveAs(Filename: dst, FileFormat: toLegacy ? 56 : 51); }   // xlExcel8 / xlOpenXMLWorkbook
                finally { wb.Close(SaveChanges: false); }
            }
            if (!File.Exists(dst)) throw new OfficeConvertException($"Microsoft {appName} 沒有產生轉換後的檔案。");
        }
        catch (COMException ex)
        {
            throw new OfficeConvertException($"Microsoft {appName} 無法轉換此檔（可能有密碼保護或檔案損壞）：{ex.Message}", ex);
        }
        catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException ex)
        {
            throw new OfficeConvertException($"Microsoft {appName} 版本不支援自動轉換：{ex.Message}", ex);
        }
        finally
        {
            if (app != null)
            {
                try { app.Quit(); } catch { /* already gone */ }
                try { Marshal.FinalReleaseComObject(app); } catch { }
            }
        }
    }
}
