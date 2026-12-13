package config

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"k8s.io/apimachinery/pkg/types"
)

func TestTTSOfficialRuntime(t *testing.T) {
	if os.Getenv("HERMES_RUNTIME_TEST") != "1" {
		t.Skip("requires pinned Hermes image")
	}
	root, _ := filepath.Abs("../..")
	dir := t.TempDir()
	_ = os.Chmod(dir, 0755)
	for name, raw := range map[string]string{
		"inherited": `{"enabled":true,"model":"fish-s2-pro","voice":"default"}`,
		"override":  `{"enabled":true,"model":"speech-custom","voice":"custom","baseURL":"http://127.0.0.1:18961/speech/v1","apiKeySecretRef":{},"speed":1.25,"language":"ru","responseMode":"All"}`,
		"request":   `{"enabled":true,"model":"fish-s2-pro","voice":"default","responseMode":"OnRequest"}`,
		"none":      `{"enabled":true,"model":"fish-s2-pro","voice":"default","auth":"None"}`,
		"disabled":  `null`,
	} {
		h, r := fixture()
		if os.Getenv("HERMES_RUNTIME_VERSION") != "v2026.9.14" {
			h.Spec.Version, r.Version = "v1.0.3", "v1.0.3"
			r.Adapter = "v103"
		}
		h.Spec.Model.BaseURL = "http://127.0.0.1:18961/v1"
		withTTS(t, h, raw)
		if name == "override" {
			h.Spec.Tools.Enabled = []string{"terminal"}
		}
		src := sources()
		src[types.NamespacedName{Namespace: "tenant", Name: "maria-hermes-secret"}].Data["TTS_API_KEY"] = []byte("separate-tts-key")
		b, err := Render(h, r, src)
		if err != nil {
			t.Fatal(err)
		}
		creds := map[string]string{}
		for k, v := range b.SecretData {
			creds[k] = string(v)
		}
		data, _ := json.Marshal(map[string]any{"bundle": json.RawMessage(b.JSON), "credentials": creds})
		if err = os.WriteFile(filepath.Join(dir, name+".json"), data, 0644); err != nil {
			t.Fatal(err)
		}
	}
	image := os.Getenv("HERMES_RUNTIME_IMAGE")
	if image == "" {
		image = "nousresearch/hermes-agent@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761"
	}
	cmd := exec.Command("docker", "run", "--rm", "--pull=never", "--user", "10000:10000", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--network=none", "--tmpfs", "/tmp:rw,nosuid,nodev", "--entrypoint", "/opt/hermes/.venv/bin/python", "-v", root+"/runtime:/runtime:ro", "-v", root+"/internal/config/testdata:/checks:ro", "-v", dir+":/fixtures:ro", image, "-I", "/checks/verify_tts.py")
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("native TTS: %v\n%s", err, out)
	}
	t.Log(string(out))
}
