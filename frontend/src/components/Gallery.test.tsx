import { fireEvent, render, screen } from "@testing-library/react";
import Gallery from "./Gallery";

const photos = [1, 2, 3].map((id) => ({ id, url: `/public/photos/${id}`, position: id - 1 }));

it("clamps the selected photo when refreshed photos have fewer entries", () => {
  const { rerender } = render(<Gallery photos={photos} />);
  fireEvent.click(screen.getByRole("button", { name: "Show photo 3" }));
  expect(screen.getAllByAltText("")[0]).toHaveAttribute("src", "/public/photos/3");

  rerender(<Gallery photos={photos.slice(0, 2)} />);
  expect(screen.getAllByAltText("")[0]).toHaveAttribute("src", "/public/photos/2");
  expect(screen.getByText("2 / 2")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Next photo" }));
  expect(screen.getAllByAltText("")[0]).toHaveAttribute("src", "/public/photos/1");
});

it("keeps an open lightbox in range and closes it when all photos disappear", () => {
  const { rerender } = render(<Gallery photos={photos} />);
  fireEvent.click(screen.getByRole("button", { name: "Show photo 3" }));
  fireEvent.click(screen.getAllByAltText("")[0]!);
  expect(screen.getByRole("button", { name: "Close gallery" })).toBeVisible();
  expect(document.body.style.overflow).toBe("hidden");

  rerender(<Gallery photos={photos.slice(0, 2)} />);
  const displayedPhotos = screen.getAllByAltText("");
  expect(displayedPhotos[0]).toHaveAttribute("src", "/public/photos/2");
  expect(displayedPhotos[displayedPhotos.length - 1]).toHaveAttribute("src", "/public/photos/2");
  expect(screen.getAllByText("2 / 2")).toHaveLength(2);

  rerender(<Gallery photos={[]} />);
  expect(screen.queryAllByAltText("")).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "Close gallery" })).not.toBeInTheDocument();
  expect(document.body.style.overflow).toBe("");

  rerender(<Gallery photos={photos.slice(0, 1)} />);
  expect(screen.getByAltText("")).toHaveAttribute("src", "/public/photos/1");
  expect(screen.queryByRole("button", { name: "Close gallery" })).not.toBeInTheDocument();
});
