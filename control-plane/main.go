package main

import (
	"encoding/json"
	"log"
	"net/http"
	"os"
	"time"
)

const (
	productName        = "Mohawk Fabric"
	controlPlaneVersion = "0.1.0"
	contractVersion    = "1.0.0"
)

type versionResponse struct {
	Name               string `json:"name"`
	Version            string `json:"version"`
	ContractVersion    string `json:"contract_version"`
	DefaultTransport  string `json:"default_transport"`
	Plugin             string `json:"plugin"`
}

type federationStatus struct {
	Enabled bool   `json:"enabled"`
	State   string `json:"state"`
}

type pluginStatus struct {
	Configured bool   `json:"configured"`
	Transport  string `json:"transport"`
	Note       string `json:"note"`
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func methodNotAllowed(w http.ResponseWriter, allowed string) {
	w.Header().Set("Allow", allowed)
	writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
}

func newMux() *http.ServeMux {
	mux := http.NewServeMux()

	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			methodNotAllowed(w, http.MethodGet)
			return
		}
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})

	mux.HandleFunc("/version", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			methodNotAllowed(w, http.MethodGet)
			return
		}
		writeJSON(w, http.StatusOK, versionResponse{
			Name:              productName,
			Version:           controlPlaneVersion,
			ContractVersion:   contractVersion,
			DefaultTransport:  "ggml-rpc",
			Plugin:            "disabled",
		})
	})

	mux.HandleFunc("/api/federation/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			methodNotAllowed(w, http.MethodGet)
			return
		}
		writeJSON(w, http.StatusOK, federationStatus{Enabled: false, State: "research_beta"})
	})

	mux.HandleFunc("/api/plugin/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			methodNotAllowed(w, http.MethodGet)
			return
		}
		writeJSON(w, http.StatusOK, pluginStatus{
			Configured: false,
			Transport:  "ggml-rpc",
			Note:       "optional AF_XDP plugin is not configured; core runs without it",
		})
	})

	return mux
}

func main() {
	addr := os.Getenv("CONTROL_PLANE_ADDR")
	if addr == "" {
		addr = "127.0.0.1:8080"
	}

	server := &http.Server{
		Addr:              addr,
		Handler:           newMux(),
		ReadHeaderTimeout: 5 * time.Second,
	}

	log.Printf("Mohawk Fabric control plane listening on %s", addr)
	if err := server.ListenAndServe(); err != nil && err != http.ErrServerClosed {
		log.Fatal(err)
	}
}