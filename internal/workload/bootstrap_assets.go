package workload

import (
	"crypto/sha256"
	"embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"strings"

	corev1 "k8s.io/api/core/v1"
)

//go:embed assets/*.py assets/adapters/*.py assets/SHA256SUMS
var runtimeAssets embed.FS

// assets is the immutable 0.4.3 snapshot. Keep the same virtual paths and
// ordering when hashing each release, so installing the operator alone
// does not roll agents that have not opted into the new runtime.
//
//go:embed v103/assets/*.py v103/assets/adapters/*.py v103/assets/SHA256SUMS
var assets103 embed.FS

func assetsFor(adapter string) (fs.FS, error) {
	switch adapter {
	case "v20260914":
		return runtimeAssets, nil
	case "v103":
		return fs.Sub(assets103, "v103")
	default:
		return nil, fmt.Errorf("unsupported runtime adapter %q", adapter)
	}
}

// RuntimeAssetsChecksum identifies the actual shipped script bytes, including
// adapters. It changes even if the catalog's adapter module name stays the same.
func RuntimeAssetsChecksum() string {
	return assetsChecksum(runtimeAssets)
}
func assetsChecksum(source fs.FS) string {
	data := map[string]string{}
	// The embedded filesystem cannot fail. Hash actual contents rather than
	// trusting the generated manifest: byte-only adapter changes must roll Pods.
	_ = fs.WalkDir(source, "assets", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			panic(err)
		}
		if !d.IsDir() && strings.HasSuffix(path, ".py") {
			content, err := fs.ReadFile(source, path)
			if err != nil {
				panic(err)
			}
			data[path] = string(content)
		}
		return nil
	})
	raw, _ := json.Marshal(data)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func bootstrapData(source fs.FS) (map[string]string, []corev1.KeyToPath, error) {
	data := map[string]string{}
	items := []corev1.KeyToPath{}
	err := fs.WalkDir(source, "assets", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() || !strings.HasSuffix(path, ".py") {
			return nil
		}
		b, err := fs.ReadFile(source, path)
		if err != nil {
			return err
		}
		relative := strings.TrimPrefix(path, "assets/")
		key := strings.ReplaceAll(relative, "/", "__")
		data[key] = string(b)
		items = append(items, corev1.KeyToPath{Key: key, Path: relative})
		return nil
	})
	return data, items, err
}
