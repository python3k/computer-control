param(
    [switch]$Silent,
    [ValidateRange(0, 100)][Nullable[int]]$VoiceVolume,
    [ValidateRange(-10, 10)][Nullable[int]]$VoiceRate
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
Add-Type -ReferencedAssemblies System.Speech -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Speech.Synthesis;

public static class VoiceWorker {
    static readonly object OutputGate = new object();
    static readonly object IdGate = new object();
    static readonly Dictionary<Prompt, string> IdsByPrompt = new Dictionary<Prompt, string>();
    static StreamWriter output;

    public static void Run(bool silent, int? volume, int? rate) {
        output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false));
        output.AutoFlush = true;
        StreamReader input = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false));
        using (SpeechSynthesizer synth = new SpeechSynthesizer()) {
            if (silent) {
                synth.SetOutputToNull();
            } else {
                synth.SetOutputToDefaultAudioDevice();
            }
            if (volume.HasValue) {
                synth.Volume = volume.Value;
            }
            if (rate.HasValue) {
                synth.Rate = rate.Value;
            }
            synth.SpeakStarted += (s, e) => Emit("started", IdOf(e.Prompt), "");
            synth.SpeakProgress += (s, e) => Emit("word", IdOf(e.Prompt),
                ",\"text\":" + Quote(e.Text) + ",\"audio_ms\":" + AudioMs(e.AudioPosition) + ",\"char_position\":" + e.CharacterPosition);
            synth.BookmarkReached += (s, e) => Emit("mark", IdOf(e.Prompt),
                ",\"name\":" + Quote(e.Bookmark) + ",\"audio_ms\":" + AudioMs(e.AudioPosition));
            synth.SpeakCompleted += (s, e) => Emit(e.Cancelled ? "cancelled" : "done", ReleaseId(e.Prompt), "");
            Emit("ready", null, "");
            string line;
            while ((line = input.ReadLine()) != null) {
                Handle(synth, line);
            }
            synth.SpeakAsyncCancelAll();
        }
    }

    static void Handle(SpeechSynthesizer synth, string line) {
        if (line == "stop") {
            synth.SpeakAsyncCancelAll();
            return;
        }
        if (line.StartsWith("speak ")) {
            string rest = line.Substring(6);
            int separator = rest.IndexOf(' ');
            if (separator > 0) {
                string id = rest.Substring(0, separator);
                Prompt prompt = new Prompt(rest.Substring(separator + 1));
                lock (IdGate) {
                    IdsByPrompt[prompt] = id;
                }
                synth.SpeakAsync(prompt);
                return;
            }
        }
        Emit("error", null, ",\"message\":" + Quote("unknown command: " + line));
    }

    static string IdOf(Prompt prompt) {
        lock (IdGate) {
            string id;
            return IdsByPrompt.TryGetValue(prompt, out id) ? id : null;
        }
    }

    static string ReleaseId(Prompt prompt) {
        lock (IdGate) {
            string id;
            if (!IdsByPrompt.TryGetValue(prompt, out id)) {
                return null;
            }
            IdsByPrompt.Remove(prompt);
            return id;
        }
    }

    static long AudioMs(TimeSpan position) {
        return (long)position.TotalMilliseconds;
    }

    static void Emit(string eventName, string id, string fields) {
        string idField = id == null ? "null" : Quote(id);
        string json = "{\"event\":" + Quote(eventName) + ",\"id\":" + idField + fields + "}";
        lock (OutputGate) {
            output.Write(json + "\n");
        }
    }

    static string Quote(string value) {
        if (value == null) {
            return "null";
        }
        StringBuilder quoted = new StringBuilder("\"");
        foreach (char c in value) {
            if (c == '"') { quoted.Append("\\\""); }
            else if (c == '\\') { quoted.Append("\\\\"); }
            else if (c < ' ') { quoted.Append("\\u").Append(((int)c).ToString("x4")); }
            else { quoted.Append(c); }
        }
        return quoted.Append('"').ToString();
    }
}
"@
[VoiceWorker]::Run($Silent.IsPresent, $VoiceVolume, $VoiceRate)
