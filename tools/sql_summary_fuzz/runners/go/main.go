package main

import (
	"encoding/json"
	"os"
)

func main() {
	var cases []struct {
		Q string `json:"q"`
		S string `json:"s"`
	}
	raw, err := os.ReadFile("/w/corpus.json")
	if err != nil {
		panic(err)
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		panic(err)
	}
	out := make([]string, len(cases))
	for i, c := range cases {
		out[i] = querySummary(c.Q, c.S)
	}
	data, _ := json.Marshal(out)
	if err := os.WriteFile("/w/out.go.json", data, 0o644); err != nil {
		panic(err)
	}
}
