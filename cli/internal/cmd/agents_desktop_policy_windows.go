package cmd

import (
	"errors"
	"fmt"
	"strconv"

	"golang.org/x/sys/windows/registry"
)

func init() {
	readDesktopRoutePolicyValues = readWindowsDesktopRoutePolicy
}

func readWindowsDesktopRoutePolicy() (map[string]desktopPolicyValue, error) {
	key, err := registry.OpenKey(registry.LOCAL_MACHINE, `SOFTWARE\Policies\Claude`, registry.QUERY_VALUE)
	if err != nil {
		return nil, err
	}
	defer key.Close()
	values := map[string]desktopPolicyValue{}
	for _, setting := range claudeDesktopDirectSettings("", "", false) {
		name := setting.Key
		_, kind, err := key.GetValue(name, nil)
		if errors.Is(err, registry.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, err
		}
		switch kind {
		case registry.SZ, registry.EXPAND_SZ:
			data, _, err := key.GetStringValue(name)
			if err != nil {
				return nil, err
			}
			valueType := "REG_SZ"
			if kind == registry.EXPAND_SZ {
				valueType = "REG_EXPAND_SZ"
			}
			values[name] = desktopPolicyValue{valueType, data}
		case registry.DWORD, registry.QWORD:
			data, _, err := key.GetIntegerValue(name)
			if err != nil {
				return nil, err
			}
			valueType := "REG_DWORD"
			if kind == registry.QWORD {
				valueType = "REG_QWORD"
			}
			values[name] = desktopPolicyValue{valueType, strconv.FormatUint(data, 10)}
		default:
			return nil, fmt.Errorf("cannot back up the registry type of %s", name)
		}
	}
	return values, nil
}
