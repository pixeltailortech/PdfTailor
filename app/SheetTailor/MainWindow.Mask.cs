using System;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows.Threading;
using SheetTailor.Models;

namespace SheetTailor;

/// <summary>個資遮碼 (功能 8): showing which cells the output would mask. The masking itself is
/// done by the engine, on the copy it writes out; the table here keeps its values.</summary>
public partial class MainWindow
{
    private readonly MaskSettings _mask = new();
    // lets typing in the word list settle before asking
    private readonly DispatcherTimer _maskWait = new() { Interval = TimeSpan.FromMilliseconds(350) };
    private int _maskAsk;               // only the newest question is shown

    private void SetUpMask()
    {
        OutputMask.Use(_mask);
        BatchPage.Use(_mask);
        _maskWait.Tick += async (_, _) =>
        {
            _maskWait.Stop();
            await PreviewMask(_doc);
        };
        _mask.Changed += () =>
        {
            _maskWait.Stop();
            if (!_mask.On || _mask.Unusable)
            {
                _maskAsk++;
                foreach (var doc in _docs) doc.ClearMask();
                if (_doc != null) Redraw();
                else UpdateState();
                return;
            }
            foreach (var doc in _docs)
                if (doc != _doc) doc.ClearMask(); // asked again when it is shown
            UpdateState();
            _maskWait.Start();
        };
    }

    /// <summary>Asks the engine which places of a table the output would mask.</summary>
    private async Task PreviewMask(SheetDoc? doc)
    {
        var ask = ++_maskAsk;
        if (doc == null || _closing || !_mask.On || _mask.Unusable) return;
        var version = doc.Version;
        try
        {
            var args = new JsonObject
            {
                ["table"] = doc.Json.DeepClone(), ["mask"] = _mask.Request(), ["rocDate"] = Roc,
            };
            var result = await _engine.CallAsync("tableMaskPreview", args);
            if (ask == _maskAsk && result is JsonObject preview && doc.ShowMask(preview, version) && doc == _doc)
                Redraw();
        }
        catch (EngineException ex)
        {
            if (!_closing) SetStatus("預覽遮碼時發生問題：" + ex.Message);
        }
    }

    /// <summary>The line of the mask panel about the table on screen.</summary>
    private void ShowMaskSummary()
    {
        if (_mask.Unusable) return; // the panel says what is missing
        var doc = _doc;
        if (!_mask.On || doc == null || doc.MaskedCount < 0)
        {
            OutputMask.Tell("", false);
            return;
        }
        var count = doc.MaskedCount;
        var more = _docs.Count > 1 ? "（xlsx 的其他表格也會照樣遮）" : "";
        OutputMask.Tell(count == 0
            ? "這個表格沒有找到要遮的內容，請自行確認。" + more
            : $"這個表格輸出時會遮 {count} 處（格子角落有鎖頭{(doc.MaskedAbove ? "；標題或說明列也有" : "")}）。{more}",
            count == 0);
    }

    /// <summary>What to tell the user about the masking of something just written.</summary>
    private string MaskNotes(JsonNode? result, bool xlsx)
    {
        if (result?["masked"] == null) return "";
        var count = CellView.Number(result["masked"]);
        var text = count > 0 ? $"個資已遮 {count} 處。" : "個資遮碼：沒有找到要遮的內容。";
        if (xlsx && _mask.Log) text += "檔案裡另附「遮碼紀錄」工作表。";
        return text + "\n遮碼靠欄位名稱和格式判斷，送出前請打開檔案看一遍。";
    }
}
