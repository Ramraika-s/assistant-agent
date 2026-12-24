import { useCallback, useEffect, useRef, useState } from "react";

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionResultEventLike {
  results: {
    length: number;
    [index: number]: SpeechRecognitionResultLike;
  };
}

interface SpeechRecognitionErrorEventLike {
  error: string;
  message?: string;
}

export interface BrowserSpeechRecognitionInstance {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  processLocally?: boolean;
  onresult: ((event: SpeechRecognitionResultEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort?: () => void;
}

export interface BrowserSpeechRecognitionConstructor {
  new (): BrowserSpeechRecognitionInstance;
  available?: (options?: { langs?: string[]; processLocally?: boolean }) => Promise<string>;
  install?: (options?: { langs?: string[]; processLocally?: boolean }) => Promise<boolean>;
}

function getSpeechRecognitionCtor(): BrowserSpeechRecognitionConstructor | null {
  if (typeof window === "undefined") {
    return null;
  }
  const win = window as unknown as {
    SpeechRecognition?: BrowserSpeechRecognitionConstructor;
    webkitSpeechRecognition?: BrowserSpeechRecognitionConstructor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

export interface UseSpeechRecognitionOptions {
  enabled?: boolean;
  lang?: string;
  onTranscript?: (transcript: {
    finalText: string;
    interimText: string;
    combinedText: string;
  }) => void;
}

export interface UseSpeechRecognitionResult {
  supported: boolean;
  isListening: boolean;
  packInstallNeeded: boolean;
  installingPack: boolean;
  statusNotice: string | null;
  error: string | null;
  start: () => Promise<void>;
  stop: () => void;
  installVoicePack: () => Promise<void>;
  clearError: () => void;
}

const LOCAL_SPEECH_UNAVAILABLE_MSG =
  "On-device speech pack (en-IN / en-US) is unavailable in this Chrome build.";

function mapSpeechError(code: string): string {
  switch (code) {
    case "not-allowed":
    case "audio-capture":
      return "Microphone permission denied or microphone unavailable.";
    case "language-not-supported":
      return LOCAL_SPEECH_UNAVAILABLE_MSG;
    case "network":
      return "On-device speech recognition could not run offline for the selected language pack.";
    default:
      return `Dictation error: ${code}`;
  }
}

export function useSpeechRecognition(
  options: UseSpeechRecognitionOptions = {},
): UseSpeechRecognitionResult {
  const { enabled = true, lang = "en-IN", onTranscript } = options;

  const [supported, setSupported] = useState<boolean>(() =>
    enabled ? Boolean(getSpeechRecognitionCtor()) : false,
  );
  const [isListening, setIsListening] = useState(false);
  const [packInstallNeeded, setPackInstallNeeded] = useState(false);
  const [installingPack, setInstallingPack] = useState(false);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const recognitionRef = useRef<BrowserSpeechRecognitionInstance | null>(null);
  const onTranscriptRef = useRef(onTranscript);
  onTranscriptRef.current = onTranscript;
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    setSupported(enabled ? Boolean(getSpeechRecognitionCtor()) : false);
    return () => {
      mountedRef.current = false;
      if (recognitionRef.current) {
        try {
          recognitionRef.current.stop();
        } catch {
          /* ignore cleanup stop errors */
        }
        recognitionRef.current = null;
      }
    };
  }, [enabled]);

  const stop = useCallback(() => {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        /* ignore */
      }
      recognitionRef.current = null;
    }
    if (mountedRef.current) {
      setIsListening(false);
    }
  }, []);

  const start = useCallback(async () => {
    if (!enabled) {
      return;
    }
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      if (mountedRef.current) {
        setSupported(false);
        setError("Live dictation is not supported in this browser.");
      }
      return;
    }

    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        /* ignore */
      }
      recognitionRef.current = null;
    }

    setError(null);
    setPackInstallNeeded(false);
    setStatusNotice(null);

    let targetLang: string | null = null;
    let fallbackNotice: string | null = null;

    if (typeof Ctor.available === "function") {
      try {
        const primaryAvail = await Ctor.available({
          langs: [lang],
          processLocally: true,
        });
        if (primaryAvail === "available") {
          targetLang = lang;
        } else if (primaryAvail === "downloadable" || primaryAvail === "downloading") {
          if (mountedRef.current) {
            setStatusNotice(`Downloading ${lang} on-device speech pack…`);
            setInstallingPack(true);
          }
          let installedPrimary = false;
          try {
            installedPrimary =
              typeof Ctor.install === "function"
                ? await Ctor.install({ langs: [lang], processLocally: true })
                : false;
          } catch {
            installedPrimary = false;
          } finally {
            if (mountedRef.current) {
              setInstallingPack(false);
            }
          }
          if (installedPrimary) {
            targetLang = lang;
          }
        }
      } catch {
        targetLang = null;
      }

      if (!targetLang && lang !== "en-US") {
        try {
          const fallbackAvail = await Ctor.available({
            langs: ["en-US"],
            processLocally: true,
          });
          if (fallbackAvail === "available") {
            targetLang = "en-US";
            fallbackNotice = "Using local en-US speech pack (en-IN unavailable on-device)";
          } else if (fallbackAvail === "downloadable" || fallbackAvail === "downloading") {
            if (mountedRef.current) {
              setStatusNotice("Downloading en-US on-device speech pack…");
              setInstallingPack(true);
            }
            let installedFallback = false;
            try {
              installedFallback =
                typeof Ctor.install === "function"
                  ? await Ctor.install({ langs: ["en-US"], processLocally: true })
                  : false;
            } catch {
              installedFallback = false;
            } finally {
              if (mountedRef.current) {
                setInstallingPack(false);
              }
            }
            if (installedFallback) {
              targetLang = "en-US";
              fallbackNotice = "Using local en-US speech pack (en-IN unavailable on-device)";
            }
          }
        } catch {
          targetLang = null;
        }
      }

      if (!targetLang) {
        if (mountedRef.current) {
          setStatusNotice(null);
          setError(LOCAL_SPEECH_UNAVAILABLE_MSG);
        }
        return;
      }
    } else {
      targetLang = lang;
    }

    if (!mountedRef.current) {
      return;
    }
    setStatusNotice(fallbackNotice);

    const recognition = new Ctor();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = targetLang;
    if ("processLocally" in recognition || typeof Ctor.available === "function") {
      recognition.processLocally = true;
    }

    recognition.onresult = (event) => {
      const finals: string[] = [];
      const interims: string[] = [];
      for (let i = 0; i < event.results.length; i += 1) {
        const result = event.results[i];
        const piece = result?.[0]?.transcript?.trim() ?? "";
        if (!piece) {
          continue;
        }
        if (result.isFinal) {
          finals.push(piece);
        } else {
          interims.push(piece);
        }
      }
      const finalText = finals.join(" ").trim();
      const interimText = interims.join(" ").trim();
      const combinedText = [finalText, interimText].filter(Boolean).join(" ").trim();
      onTranscriptRef.current?.({ finalText, interimText, combinedText });
    };

    recognition.onerror = (event) => {
      if (!mountedRef.current) {
        return;
      }
      if (event.error === "service-not-allowed") {
        recognitionRef.current = null;
        setIsListening(false);
        setPackInstallNeeded(true);
        setError(null);
        return;
      }
      if (event.error !== "aborted" && event.error !== "no-speech") {
        recognitionRef.current = null;
        setIsListening(false);
        setError(mapSpeechError(event.error));
      }
    };

    recognition.onend = () => {
      if (recognitionRef.current === recognition) {
        recognitionRef.current = null;
      }
      if (mountedRef.current) {
        setIsListening(false);
      }
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
      if (mountedRef.current) {
        setIsListening(true);
      }
    } catch (err) {
      recognitionRef.current = null;
      if (mountedRef.current) {
        setIsListening(false);
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  }, [enabled, lang]);

  const installVoicePack = useCallback(async () => {
    if (!enabled) {
      return;
    }
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor || typeof Ctor.install !== "function") {
      setError("On-device voice pack installation is unavailable in this browser.");
      return;
    }
    setInstallingPack(true);
    setStatusNotice(`Downloading ${lang} on-device speech pack…`);
    setError(null);
    try {
      const installed = await Ctor.install({ langs: [lang], processLocally: true });
      if (!mountedRef.current) {
        return;
      }
      if (installed) {
        setPackInstallNeeded(false);
        setStatusNotice(null);
        await start();
      } else {
        setStatusNotice(null);
        setError("Could not install the on-device voice pack.");
      }
    } catch (err) {
      if (mountedRef.current) {
        setStatusNotice(null);
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (mountedRef.current) {
        setInstallingPack(false);
      }
    }
  }, [enabled, lang, start]);

  const clearError = useCallback(() => {
    setError(null);
    setStatusNotice(null);
    setPackInstallNeeded(false);
  }, []);

  return {
    supported,
    isListening,
    packInstallNeeded,
    installingPack,
    statusNotice,
    error,
    start,
    stop,
    installVoicePack,
    clearError,
  };
}
