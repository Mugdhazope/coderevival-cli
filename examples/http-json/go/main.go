package main

import (
	"bytes"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"os"
	"time"

	"github.com/go-chi/chi/v5"
)

type payload struct {
	Value   int      `json:"value"`
	Visited []string `json:"visited"`
}

func main() {
	router := chi.NewRouter()
	router.Get("/health", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	})
	client := &http.Client{Timeout: 3 * time.Second}
	router.Post("/transform", func(w http.ResponseWriter, r *http.Request) {
		var data payload
		if err := json.NewDecoder(r.Body).Decode(&data); err != nil {
			http.Error(w, "invalid payload", http.StatusBadRequest)
			return
		}
		data.Value += 2
		data.Visited = append(data.Visited, "go")
		w.Header().Set("Content-Type", "application/json")
		if next := os.Getenv("NEXT_URL"); next != "" {
			body, err := json.Marshal(data)
			if err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			response, err := client.Post(next, "application/json", bytes.NewReader(body))
			if err != nil {
				http.Error(w, err.Error(), http.StatusBadGateway)
				return
			}
			defer response.Body.Close()
			w.WriteHeader(response.StatusCode)
			_, _ = io.Copy(w, response.Body)
			return
		}
		_ = json.NewEncoder(w).Encode(data)
	})
	log.Fatal(http.ListenAndServe("127.0.0.1:"+os.Getenv("PORT"), router))
}
