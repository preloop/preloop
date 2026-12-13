package cmd

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"io"
	"slices"
	"unicode/utf16"
)

var errCodexPlist = errors.New("invalid managed property list")

// codexPlistStrings reads top-level string or data preferences. Data values
// are returned as base64 just like their XML representation.
func codexPlistStrings(data []byte, keys ...string) (map[string]string, error) {
	if bytes.HasPrefix(data, []byte("bplist00")) {
		return codexBinaryPlistStrings(data, keys)
	}
	var document struct {
		XMLName xml.Name `xml:"plist"`
		Dict    *struct {
			Entries []struct {
				XMLName xml.Name
				Text    string    `xml:",chardata"`
				Child   *struct{} `xml:",any"`
			} `xml:",any"`
		} `xml:"dict"`
	}
	decoder := xml.NewDecoder(bytes.NewReader(data))
	if err := decoder.Decode(&document); err != nil || document.Dict == nil {
		return nil, errCodexPlist
	}
	for {
		token, err := decoder.Token()
		if err == io.EOF {
			break
		}
		switch token := token.(type) {
		case xml.Comment:
		case xml.CharData:
			if len(bytes.TrimSpace(token)) != 0 {
				return nil, errCodexPlist
			}
		default:
			return nil, errCodexPlist
		}
	}
	entries := document.Dict.Entries
	if len(entries)%2 != 0 {
		return nil, errCodexPlist
	}
	result := map[string]string{}
	for i := 0; i < len(entries); i += 2 {
		key, value := entries[i], entries[i+1]
		if key.XMLName.Local != "key" || key.Child != nil {
			return nil, errCodexPlist
		}
		if !slices.Contains(keys, key.Text) {
			continue
		}
		if _, duplicate := result[key.Text]; duplicate || value.Child != nil {
			return nil, errCodexPlist
		}
		if value.XMLName.Local != "string" && value.XMLName.Local != "data" {
			return nil, errCodexPlist
		}
		result[key.Text] = value.Text
	}
	return result, nil
}

type codexBinaryPlist struct {
	objects    []byte // Header and object data, excluding the offset table.
	offsets    []byte
	offsetSize uint64
	refSize    uint64
}

// codexBinaryPlistStrings follows only the top-level dictionary references.
// Values for unrelated keys are never expanded into an object graph.
func codexBinaryPlistStrings(data []byte, keys []string) (map[string]string, error) {
	const trailerSize = 32
	if len(data) < len("bplist00")+trailerSize {
		return nil, errCodexPlist
	}
	trailerAt := uint64(len(data) - trailerSize)
	trailer := data[trailerAt:]
	offsetSize, refSize := uint64(trailer[6]), uint64(trailer[7])
	count := binary.BigEndian.Uint64(trailer[8:16])
	top := binary.BigEndian.Uint64(trailer[16:24])
	offsetAt := binary.BigEndian.Uint64(trailer[24:32])
	if offsetSize == 0 || offsetSize > 8 || refSize == 0 || refSize > 8 ||
		offsetAt < 8 || offsetAt > trailerAt || count > (trailerAt-offsetAt)/offsetSize ||
		top >= count {
		return nil, errCodexPlist
	}
	p := codexBinaryPlist{data[:offsetAt], data[offsetAt : offsetAt+count*offsetSize], offsetSize, refSize}
	root := p.object(top)
	if len(root) == 0 || root[0]>>4 != 0xd {
		return nil, errCodexPlist
	}
	refs, ok := codexPlistPayload(root, 2*p.refSize)
	if !ok {
		return nil, errCodexPlist
	}
	result := map[string]string{}
	middle := uint64(len(refs) / 2)
	for i := uint64(0); i < middle; i += p.refSize {
		key := p.object(codexPlistUint(refs[i : i+p.refSize]))
		value := p.object(codexPlistUint(refs[middle+i : middle+i+p.refSize]))
		if len(key) == 0 || len(value) == 0 {
			return nil, errCodexPlist
		}
		var name string
		switch key[0] >> 4 {
		case 5, 6, 7: // ASCII, UTF-16BE, UTF-8.
			width := uint64(1)
			if key[0]>>4 == 6 {
				width = 2
			}
			raw, ok := codexPlistPayload(key, width)
			if !ok {
				return nil, errCodexPlist
			}
			// Preference names are short ASCII. Avoid decoding large,
			// irrelevant keys, including repeatedly referenced keys.
			if len(raw) > 2*len("requirements_toml_base64") {
				continue
			}
			name = codexPlistText(raw, width)
		default:
			return nil, errCodexPlist
		}
		if !slices.Contains(keys, name) {
			continue
		}
		if _, duplicate := result[name]; duplicate {
			return nil, errCodexPlist
		}
		kind := value[0] >> 4
		width := uint64(1)
		if kind == 6 {
			width = 2
		}
		raw, ok := codexPlistPayload(value, width)
		if !ok {
			return nil, errCodexPlist
		}
		switch kind {
		case 4:
			result[name] = base64.StdEncoding.EncodeToString(raw)
		case 5, 6, 7:
			result[name] = codexPlistText(raw, width)
		default:
			return nil, errCodexPlist
		}
	}
	return result, nil
}

func (p codexBinaryPlist) object(ref uint64) []byte {
	if ref >= uint64(len(p.offsets))/p.offsetSize {
		return nil
	}
	entry := ref * p.offsetSize
	offset := codexPlistUint(p.offsets[entry : entry+p.offsetSize])
	if offset < 8 || offset >= uint64(len(p.objects)) {
		return nil
	}
	return p.objects[offset:]
}

// The low nibble holds the count, or 0xf if an integer object follows.
// Bound the count before multiplication or slicing.
func codexPlistPayload(object []byte, width uint64) ([]byte, bool) {
	count := uint64(object[0] & 0xf)
	payload := object[1:]
	if count == 0xf {
		if len(payload) == 0 || payload[0]>>4 != 1 || payload[0]&0xf > 3 {
			return nil, false
		}
		size := 1 << (payload[0] & 0xf)
		if size > len(payload)-1 {
			return nil, false
		}
		count = codexPlistUint(payload[1 : 1+size])
		payload = payload[1+size:]
	}
	if count > uint64(len(payload))/width {
		return nil, false
	}
	return payload[:count*width], true
}

func codexPlistUint(data []byte) uint64 {
	var value uint64
	for _, b := range data {
		value = value<<8 | uint64(b)
	}
	return value
}

func codexPlistText(data []byte, width uint64) string {
	if width == 1 {
		return string(data)
	}
	units := make([]uint16, len(data)/2)
	for i := range units {
		units[i] = binary.BigEndian.Uint16(data[2*i:])
	}
	return string(utf16.Decode(units))
}
