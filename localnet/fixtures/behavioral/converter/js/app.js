const KM_PER_MILE = 1.609344;
const result = document.getElementById("result");

function read(id) {
  const text = document.getElementById(id).value.trim();
  const value = Number(text);
  return text === "" || !Number.isFinite(value) ? null : value;
}

document.getElementById("to-miles").addEventListener("click", () => {
  const km = read("km");
  result.textContent = km === null ? "Enter a number" : `${km} km = ${(km / KM_PER_MILE).toFixed(2)} mi`;
});

document.getElementById("to-km").addEventListener("click", () => {
  const miles = read("miles");
  result.textContent = miles === null ? "Enter a number" : `${miles} mi = ${(miles * KM_PER_MILE).toFixed(2)} km`;
});
