import tkinter

from ui.main_window import StorageCleanerApp


def main() -> None:
    window = tkinter.Tk()
    StorageCleanerApp(window)
    window.mainloop()


if __name__ == "__main__":
    main()
