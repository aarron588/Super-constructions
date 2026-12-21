(() => {
  const countrySelects = [...document.querySelectorAll("[data-phone-country]")];
  const phoneInputs = [...document.querySelectorAll("[data-phone-number]")];
  const displayNames = typeof Intl.DisplayNames === "function"
    ? new Intl.DisplayNames(["en"], { type: "region" })
    : null;
  let regions = [];
  let loadError = null;

  function getCountrySelect(input) {
    return input.closest(".phone-input-row")?.querySelector("[data-phone-country]");
  }

  function getRegion(input) {
    const select = getCountrySelect(input);
    return regions.find((region) => region.region === select?.value);
  }

  function maximumLength(region) {
    return region?.possible_lengths?.length
      ? Math.max(...region.possible_lengths)
      : 15;
  }

  function updateLengthLimit(input) {
    const largestCountryLength = regions.reduce(
      (largest, region) => Math.max(largest, maximumLength(region)),
      15,
    );
    input.maxLength = largestCountryLength + 4;
  }

  function syncInternationalPrefix(input) {
    const raw = input.value.trim();
    if (!raw.startsWith("+") || !regions.length) return;

    const digits = raw.slice(1).replace(/\D/g, "");
    const matches = regions.filter((region) => digits.startsWith(region.calling_code));
    if (!matches.length) return;
    const longestCode = Math.max(...matches.map((region) => region.calling_code.length));
    const candidates = matches.filter((region) => region.calling_code.length === longestCode);
    const select = getCountrySelect(input);
    const selected = candidates.find((region) => region.region === select?.value)
      || candidates.find((region) => region.region === "US")
      || candidates[0];
    if (!select || !selected) return;

    select.value = selected.region;
    input.value = digits.slice(selected.calling_code.length);
  }

  function handleInput(input) {
    syncInternationalPrefix(input);
    if (!input.value.trim().startsWith("+")) {
      const region = getRegion(input);
      input.value = input.value.replace(/\D/g, "").slice(0, maximumLength(region));
    }
    updateLengthLimit(input);
  }

  function fillCountrySelect(select) {
    const options = [...regions].sort((left, right) => {
      if (left.region === "IN") return -1;
      if (right.region === "IN") return 1;
      return countryName(left.region).localeCompare(countryName(right.region));
    });
    select.replaceChildren(...options.map((region) => {
      const option = document.createElement("option");
      option.value = region.region;
      option.textContent = `${countryName(region.region)} (+${region.calling_code})`;
      return option;
    }));
    select.value = "IN";
    select.disabled = false;
  }

  function countryName(region) {
    return displayNames?.of(region) || region;
  }

  const ready = fetch("/api/phone-regions")
    .then((response) => {
      if (!response.ok) throw new Error("Unable to load country calling codes.");
      return response.json();
    })
    .then((data) => {
      if (!Array.isArray(data) || !data.some((region) => region.region === "IN" && region.calling_code === "91")) {
        throw new Error("The country calling-code list is invalid.");
      }
      regions = data.filter((region) => (
        /^[A-Z]{2}$/.test(region.region)
        && /^\d{1,3}$/.test(region.calling_code)
        && Array.isArray(region.possible_lengths)
      ));
      countrySelects.forEach(fillCountrySelect);
      phoneInputs.forEach((input) => {
        syncInternationalPrefix(input);
        updateLengthLimit(input);
      });
    })
    .catch((error) => {
      loadError = error;
      countrySelects.forEach((select) => { select.disabled = true; });
      console.error(error);
    });

  phoneInputs.forEach((input) => {
    input.addEventListener("input", () => handleInput(input));
    getCountrySelect(input)?.addEventListener("change", () => updateLengthLimit(input));
  });

  window.PhoneInputs = {
    ready,
    set(input, value) {
      input.value = value || "";
      syncInternationalPrefix(input);
      if (!input.value.trim().startsWith("+")) {
        input.value = input.value.replace(/\D/g, "");
      }
      updateLengthLimit(input);
    },
    value(input) {
      if (loadError) {
        throw new Error("Could not load country codes. Refresh the page and try again.");
      }
      syncInternationalPrefix(input);
      const raw = input.value.trim();
      const digits = raw.replace(/\D/g, "");
      if (!digits) return "";
      if (raw.startsWith("+")) {
        throw new Error("Enter a phone number with a supported country calling code.");
      }

      const region = getRegion(input);
      if (!region) throw new Error("Select a country for the phone number.");
      const validLengths = region.possible_lengths;
      if (validLengths.length && !validLengths.includes(digits.length)) {
        const expected = validLengths.length === 1
          ? `${validLengths[0]} digits`
          : `one of these lengths: ${validLengths.join(", ")} digits`;
        throw new Error(`Enter ${expected} for ${countryName(region.region)} (+${region.calling_code}).`);
      }
      return `+${region.calling_code}${digits}`;
    },
  };
})();
