package cmd

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"

	"github.com/preloop/preloop/cli/internal/api"
)

var (
	errLocalDeliveryKey = errors.New("cannot persist the delivery key; check write access to the local Preloop state directory")
	errDeliveryMachine  = errors.New("retry offboard on the machine that requested hand-back")
)

type subscriptionDelivery struct {
	SecretID string `json:"secret_id"`
	Sealed   []byte `json:"sealed"`
}

// Persist the delivery key before the server relinquishes its grant. Only the
// ciphertext can be replayed after that transaction, including on a lost reply.
func receiveSubscriptionLogin(client *api.Client, agent AgentConfig, path, secretID, query string, disabled []string) (exportedModelCredential, string, error) {
	var bundle exportedModelCredential
	statePath, err := localEnrollmentStatePath(agent.Name, agent.ConfigPath)
	if err != nil {
		return bundle, "", err
	}
	id := sha256.Sum256([]byte(client.BaseURL() + "\x00" + secretID))
	keyPath := fmt.Sprintf("%s.%x.delivery", statePath, id[:16])
	key, err := subscriptionDeliveryKey(keyPath)
	if err != nil {
		return bundle, "", errLocalDeliveryKey
	}
	if runtime.GOOS != "windows" {
		directory, err := os.Open(filepath.Dir(keyPath))
		if err != nil {
			return bundle, "", errLocalDeliveryKey
		}
		err = directory.Sync()
		_ = directory.Close()
		if err != nil {
			return bundle, "", errLocalDeliveryKey
		}
	}
	var reply subscriptionDelivery
	if err := client.Post(path+"prepare-hand-back"+query, handbackPayload(map[string]any{"delivery_key": hex.EncodeToString(key)}, disabled), &reply); err != nil {
		return bundle, keyPath, err
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return bundle, keyPath, err
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return bundle, keyPath, err
	}
	if len(reply.Sealed) < aead.NonceSize() || reply.SecretID == "" || (secretID != "" && reply.SecretID != secretID) {
		return bundle, keyPath, errors.New("invalid subscription delivery")
	}
	raw, err := aead.Open(nil, reply.Sealed[:aead.NonceSize()], reply.Sealed[aead.NonceSize():], []byte(reply.SecretID))
	if err != nil || json.Unmarshal(raw, &bundle) != nil || bundle.SecretID != reply.SecretID {
		return exportedModelCredential{}, keyPath, errDeliveryMachine
	}
	return bundle, keyPath, nil
}

func subscriptionDeliveryKey(path string) ([]byte, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return nil, err
	}
	if key, err := os.ReadFile(path); err == nil {
		if len(key) != 32 {
			return nil, errors.New("incomplete delivery key")
		}
		return key, nil
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	key := make([]byte, 32)
	if _, err := rand.Read(key); err != nil {
		return nil, err
	}
	temp, err := os.CreateTemp(filepath.Dir(path), ".delivery-*")
	if err != nil {
		return nil, err
	}
	defer os.Remove(temp.Name()) //nolint:errcheck
	if _, err = temp.Write(key); err == nil {
		err = temp.Sync()
	}
	closeErr := temp.Close()
	if err != nil {
		return nil, err
	}
	if closeErr != nil {
		return nil, closeErr
	}
	// Publish only a complete key. A concurrent offboard uses the same key.
	if err := os.Link(temp.Name(), path); os.IsExist(err) {
		return os.ReadFile(path)
	} else if err != nil {
		return nil, err
	}
	return key, nil
}
