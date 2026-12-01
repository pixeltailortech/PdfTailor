using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace SheetTailor.Services;

/// <summary>A picture from the clipboard or a drag, saved as a PNG for the engine.</summary>
public static class ClipboardImage
{
    public static readonly string Folder =
        Path.Combine(Path.GetTempPath(), "SheetTailor", "clips", Environment.ProcessId.ToString());

    public static bool Has(IDataObject data) =>
        data.GetDataPresent("PNG") || data.GetDataPresent(DataFormats.Dib) || data.GetDataPresent(DataFormats.Bitmap);

    /// <summary>Writes the picture to a temporary PNG, or null when there is none. PNG data is
    /// taken as it is; a DIB is decoded without its alpha channel, which some programs leave
    /// at zero (WPF's own Clipboard.GetImage then shows a blank picture).</summary>
    public static string? Save(IDataObject data)
    {
        try
        {
            if (!Has(data)) return null;
            Directory.CreateDirectory(Folder);
            var path = Path.Combine(Folder, $"clip-{DateTime.Now:yyyyMMdd-HHmmss-fff}.png");
            if (data.GetDataPresent("PNG") && data.GetData("PNG") is MemoryStream png)
            {
                File.WriteAllBytes(path, png.ToArray());
                return path;
            }
            BitmapSource? picture = null;
            if (data.GetDataPresent(DataFormats.Dib) && data.GetData(DataFormats.Dib) is MemoryStream dib)
                picture = DecodeDib(dib.ToArray());
            if (picture == null && data.GetDataPresent(DataFormats.Bitmap))
                picture = data.GetData(DataFormats.Bitmap) as BitmapSource;
            if (picture == null) return null;
            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(picture));
            using (var file = File.Create(path)) encoder.Save(file);
            return path;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException
                                   or ExternalException or ArgumentException or InvalidOperationException
                                   or FormatException)
        {
            return null;
        }
    }

    public static void CleanUp()
    {
        try { if (Directory.Exists(Folder)) Directory.Delete(Folder, true); }
        catch { /* temp files: best effort */ }
    }

    /// <summary>A packed DIB (BITMAPINFO + pixels) with a BMP file header in front, decoded.</summary>
    private static BitmapSource? DecodeDib(byte[] dib)
    {
        if (dib.Length < 40) return null;
        int headerSize = BitConverter.ToInt32(dib, 0);
        short bpp = BitConverter.ToInt16(dib, 14);
        int compression = BitConverter.ToInt32(dib, 16);
        int used = BitConverter.ToInt32(dib, 32);
        int masks = headerSize == 40 && (compression == 3 || compression == 6) ? (compression == 3 ? 12 : 16) : 0;
        int palette = used > 0 ? used : bpp <= 8 ? 1 << bpp : 0;
        int offset = 14 + headerSize + masks + palette * 4;
        var file = new byte[14 + dib.Length];
        file[0] = (byte)'B';
        file[1] = (byte)'M';
        BitConverter.GetBytes(file.Length).CopyTo(file, 2);
        BitConverter.GetBytes(offset).CopyTo(file, 10);
        Buffer.BlockCopy(dib, 0, file, 14, dib.Length);
        using var stream = new MemoryStream(file);
        var decoder = new BmpBitmapDecoder(stream, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
        BitmapSource frame = decoder.Frames[0];
        if (frame.Format == PixelFormats.Bgra32 || frame.Format == PixelFormats.Pbgra32)
            frame = new FormatConvertedBitmap(frame, PixelFormats.Bgr32, null, 0); // ignore the alpha byte
        if (!frame.IsFrozen && frame.CanFreeze) frame.Freeze();
        return frame;
    }
}
