package cmd

import "testing"

func TestManualPendingValidationRecordsDeclinedRouting(t *testing.T) {
	declined := manualPendingValidation(false, true)
	if declined["model_routing_disabled"] != true || declined["model_routing"] != false {
		t.Fatalf("declined routing not recorded: %#v", declined)
	}
	routed := manualPendingValidation(true, false)
	if _, ok := routed["model_routing_disabled"]; ok {
		t.Fatalf("routed setup must not claim routing was declined: %#v", routed)
	}
}

func TestManualRoutingDeclined(t *testing.T) {
	marked := &managedAgentEnrollmentSummary{ValidationResult: map[string]interface{}{"model_routing_disabled": true}}
	legacy := &managedAgentEnrollmentSummary{ValidationResult: map[string]interface{}{"manual_apply": true}}
	cases := []struct {
		name       string
		enrollment *managedAgentEnrollmentSummary
		level      string
		routes     bool
		want       bool
	}{
		{"marked by this CLI", marked, "", false, true},
		{"older CLI, native level", legacy, "native", false, true},
		{"older CLI, tools level", legacy, "tools", false, true},
		{"routing wanted but not configured", legacy, "spend", false, false},
		{"routes models", marked, "native", true, false},
	}
	for _, tc := range cases {
		if got := manualRoutingDeclined(tc.enrollment, tc.level, tc.routes); got != tc.want {
			t.Errorf("%s: got %v, want %v", tc.name, got, tc.want)
		}
	}
}
