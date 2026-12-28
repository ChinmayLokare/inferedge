package main

import (
	"testing"
)

func TestInitAdmissionSize(t *testing.T) {
	tests := []struct {
		name string
		env  string
		want int
	}{
		{"unset uses default", "", 500},
		{"valid value", "3", 3},
		{"zero falls back to default", "0", 500},
		{"negative falls back to default", "-4", 500},
		{"not a number falls back to default", "abc", 500},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Setenv("ADMISSION_QUEUE_SIZE", tt.env)
			initAdmission()

			if got := cap(admissionSlots); got != tt.want {
				t.Errorf("capacity = %d, want %d", got, tt.want)
			}
		})
	}
}

func TestAdmissionRejectsWhenFullAndRecovers(t *testing.T) {
	t.Setenv("ADMISSION_QUEUE_SIZE", "2")
	initAdmission()

	steps := []struct {
		action string
		want   bool
	}{
		{"acquire", true},
		{"acquire", true},
		{"acquire", false}, // full: rejected immediately, no waiting
		{"release", true},
		{"acquire", true}, // a freed slot can be reused
		{"acquire", false},
	}

	for i, step := range steps {
		switch step.action {
		case "acquire":
			if got := tryAcquireAdmission(); got != step.want {
				t.Fatalf("step %d: tryAcquireAdmission() = %v, want %v", i, got, step.want)
			}
		case "release":
			releaseAdmission()
		}
	}
}
