import { useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  CausalityResponse,
  DiagnosisResponse,
  RunIntegrity
} from "../api/types";

export function useRunAnalysis({
  runId,
  apiOnline,
  reportAvailable,
  reload
}: {
  runId: string;
  apiOnline: boolean;
  reportAvailable: boolean;
  reload: number;
}) {
  const [integrity, setIntegrity] = useState<RunIntegrity | null>(null);
  const [integrityError, setIntegrityError] = useState<unknown>(null);
  const [integrityLoading, setIntegrityLoading] = useState(false);
  const [causality, setCausality] = useState<CausalityResponse | null>(null);
  const [causalityError, setCausalityError] = useState<unknown>(null);
  const [causalityLoading, setCausalityLoading] = useState(false);
  const [diagnosis, setDiagnosis] = useState<DiagnosisResponse | null>(null);
  const [diagnosisError, setDiagnosisError] = useState<unknown>(null);
  const [diagnosisLoading, setDiagnosisLoading] = useState(false);

  useEffect(() => {
    setIntegrity(null);
    setIntegrityError(null);
    setCausality(null);
    setCausalityError(null);
    setDiagnosis(null);
    setDiagnosisError(null);
  }, [runId]);

  useEffect(() => {
    if (!apiOnline) {
      return;
    }
    let cancelled = false;
    setIntegrityLoading(true);
    setIntegrityError(null);
    api
      .integrity(runId)
      .then((value) => {
        if (!cancelled) {
          setIntegrity(value);
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setIntegrityError(cause);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setIntegrityLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [apiOnline, runId, reload]);

  useEffect(() => {
    if (!apiOnline || !reportAvailable) {
      return;
    }
    let cancelled = false;
    setCausalityLoading(true);
    setDiagnosisLoading(true);
    setCausalityError(null);
    setDiagnosisError(null);

    api
      .causality(runId)
      .then((value) => {
        if (!cancelled) {
          setCausality(value);
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setCausalityError(cause);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setCausalityLoading(false);
        }
      });

    api
      .diagnosis(runId)
      .then((value) => {
        if (!cancelled) {
          setDiagnosis(value);
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setDiagnosisError(cause);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setDiagnosisLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [apiOnline, reportAvailable, runId, reload]);

  return {
    integrity,
    integrityError,
    integrityLoading,
    causality,
    causalityError,
    causalityLoading,
    diagnosis,
    diagnosisError,
    diagnosisLoading
  };
}
